"""Synthetic long-article tests (real Poppler extraction; no Google requests)."""
import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import ValidationError
from starlette.testclient import TestClient

from app import drafting as D, draft_pdf as PDF
from app.config import Config
from app.server import build_app
from app.package import FileRef
from test_drafting import CONFIG, model_rows, response


def tiny_article_pdf(count, *, first=409, empty=None, wrong_header=None):
    # Build a legal synthetic PDF using basic text objects; no external PDF
    # authoring dependency or source manuscript needed for the regression.
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', None,
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>']
    kids = []
    for i in range(count):
        page = len(objects) + 1
        kids.append(f'{page} 0 R')
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {page+1} 0 R >>'.encode())
        if i == empty:
            stream = b''
        else:
            printed = first + i + (1 if i == wrong_header else 0)
            lines = [f'{printed} · Interpreter 99 (2099)'.replace('(','\\(').replace(')','\\)')]
            lines += [f'Synthetic marker p{i:03d} l{j:02d}: fictional text about a beacon and a lantern.' for j in range(42)]
            stream = ('BT /F1 9 Tf 45 760 Td 15 TL ' + ' T* '.join('('+s+') Tj' for s in lines) + ' ET').encode('cp1252')
        objects.append(b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream')
    objects[1]=f'<< /Type /Pages /Count {count} /Kids [{" ".join(kids)}] >>'.encode()
    data=bytearray(b'%PDF-1.4\n'); offsets=[0]
    for i,obj in enumerate(objects,1):
        offsets.append(len(data)); data.extend(f'{i} 0 obj\n'.encode()+obj+b'\nendobj\n')
    xref=len(data); data.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
    for off in offsets[1:]:data.extend(f'{off:010d} 00000 n \n'.encode())
    data.extend(f'trailer\n<< /Root 1 0 R /Size {len(offsets)} >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(data)


def request(count=100, **kw):
    return D.PdfDraftInput.model_validate(dict(article_title='Synthetic Beacon Article',author='Fictional Author',
        first_printed_page=409,last_printed_page=408+count,source_approved=True,**kw))


@unittest.skipUnless(shutil.which('pdfinfo') and shutil.which('pdftotext'), 'Poppler required')
class LongPdf(unittest.TestCase):
    def test_complete_100_page_article_and_single_provider_call(self):
        spec=PDF.extract_pdf(tiny_article_pdf(100),request())
        self.assertEqual([p.page for p in spec.source_pages],list(range(409,509)))
        self.assertGreater(sum(len(p.text) for p in spec.source_pages),100_000)
        for i,p in enumerate(spec.source_pages):
            self.assertIn(f'p{i:03d} l41',p.text)
        captured=[]
        def handler(req):
            captured.append(json.loads(req.content))
            self.assertEqual(req.extensions['timeout']['read'],1800)
            rows=model_rows()
            for row in rows:row['source_pages']=[409,508]
            return httpx.Response(200,json=response({'status':'draft','throughline':'Synthetic test','rows':rows,'editor_checks':[]}))
        out=asyncio.run(D.generate(spec,CONFIG,transport=httpx.MockTransport(handler)))
        self.assertEqual(out['status'],'draft_only')
        self.assertEqual(len(captured),1)
        sent=json.loads(captured[0]['contents'][0]['parts'][0]['text'])['source_pages']
        self.assertEqual(sent,[p.model_dump() for p in spec.source_pages])
        self.assertEqual(captured[0]['generationConfig']['thinkingConfig'],{'thinkingLevel':'HIGH'})

    def test_wrong_range_blank_and_bad_header_fail_before_generation(self):
        for data,req,expected in [(tiny_article_pdf(3),request(2),'consecutive printed range'),
                                  (tiny_article_pdf(3,empty=1),request(3),'no extractable text'),
                                  (tiny_article_pdf(3,wrong_header=1),request(3),'header conflicts'),
                                  (b'not PDF',request(2),'readable PDF')]:
            with self.subTest(expected=expected), self.assertRaisesRegex(D.DraftError,expected):
                PDF.extract_pdf(data,req)

    def test_mcp_pdf_schema_requires_file_and_approved_source(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'SCRIPT_DRAFT_ENABLED':'1','SCRIPT_GEMINI_API_KEY':'test-neon-key'}):
            cfg=Config(allow_no_auth=True,auth_token='',gcs_bucket='',public_base_url='http://localhost:3000',jobs_dir=Path(tmp))
            app=build_app(cfg); job=uuid.uuid4().hex; calls=[]
            async def mock(spec,dc):
                calls.append(spec)
                return {'status':'draft_only','rows':[], 'usage':{'input_tokens':80000}}
            req=request().model_dump(); files=[{'download_url':'https://example.invalid/signed-file','file_id':'synthetic'}]
            with patch.object(PDF,'_download',return_value=tiny_article_pdf(100)) as download,patch.object(D,'generate',mock),TestClient(app,base_url='http://localhost:3000') as client:
                def rpc(method,params):
                    r=client.post('/mcp',headers={'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-06-18'},json={'jsonrpc':'2.0','id':1,'method':method,'params':params})
                    self.assertEqual(r.status_code,200); return r.json()['result']
                tools=rpc('tools/list',{})['tools']; tool=next(t for t in tools if t['name']=='draft_script_pdf')
                self.assertIn('files',tool['inputSchema']['required'])
                self.assertEqual(tool['_meta']['openai/fileParams'],['files'])
                self.assertNotIn('$ref',json.dumps(tool['inputSchema']))
                want=lambda **more:rpc('tools/call',{'name':'draft_script_pdf','arguments':{'request':req,'files':files,'request_id':job,**more}})
                denied=want(request=dict(req,source_approved=False));self.assertTrue(denied['isError']);self.assertFalse(download.called);self.assertFalse(calls)
                bad=want(request_id='bad');self.assertTrue(bad['isError']);self.assertFalse(download.called)
                start=want();self.assertEqual(start['structuredContent']['state'],'queued')
                for _ in range(50):
                    result=rpc('tools/call',{'name':'draft_job_status','arguments':{'job_id':job,'wait_seconds':0}})['structuredContent']
                    if result['state']=='done':break
                    time.sleep(.01)
                self.assertEqual(result['state'],'done');self.assertEqual(len(calls),1)
                self.assertEqual(len(calls[0].source_pages),100)
                self.assertEqual(result['result']['usage']['input_tokens'],80000)
                status=rpc('tools/call',{'name':'renderer_status','arguments':{}})['structuredContent']['script_drafting']
                self.assertEqual(status['max_source_pages'],150)
                self.assertEqual(status['max_source_chars'],1_200_000)
                self.assertEqual(status['provider_timeout_seconds'],1800)
                self.assertEqual(status['job_unknown_after_seconds'],1920)


class LongText(unittest.TestCase):
    def test_text_path_allows_100_dense_pages_and_rejects_over_limit(self):
        metadata=dict(article_title='Synthetic dense pages',author='Fixture',source_approved=True)
        pages=[dict(page=i+1,text='x'*D.MAX_SOURCE_PAGE_CHARS) for i in range(100)]
        spec=D.DraftInput.model_validate(dict(metadata,source_pages=pages))
        self.assertEqual(sum(len(p.text) for p in spec.source_pages),D.MAX_SOURCE_CHARS)
        self.assertEqual(D.PROVIDER_TIMEOUT_SECONDS,1800)
        with self.assertRaises(ValidationError):D.DraftInput.model_validate(dict(metadata,source_pages=pages+[dict(page=101,text='x')]))
        with self.assertRaises(ValidationError):D.DraftInput.model_validate(dict(metadata,source_pages=[dict(page=i+1,text='x') for i in range(151)]))

if __name__=='__main__': unittest.main()
