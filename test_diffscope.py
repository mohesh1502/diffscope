import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import diffscope as d


class SnapshotTests(unittest.TestCase):
    def test_demo(self):
        snapshot=d.report(d.parse(d.DEMO),'sample')
        self.assertEqual((snapshot['plus'],snapshot['minus'],snapshot['binary'],snapshot['check']),(203,44,1,2))
        self.assertEqual(snapshot['files'][0]['path'],'src/billing/invoice.ts')

    def test_empty(self):
        self.assertEqual(d.report(d.parse(b''),'base')['files'],[])

    def test_rename(self):
        row=d.parse(b'0\t0\t\0a\0b\0')[0]
        self.assertEqual((row['previous'],row['path']),('a','b'))

    def test_binary(self):
        self.assertTrue(d.parse(b'-\t-\tlogo.jpg\0')[0]['binary'])

    def test_control_chars(self):
        raw=b'1\t0\t\x1b[31m\t\nabc\x80\0'
        out=''.join(d.terminal(d.report(d.parse(raw),'staged')))
        for c in ['\x1b','\t','\n','\x80']:
            self.assertNotIn(c,out)

    def test_unicode(self):
        self.assertEqual(d.display('நன்றி🚀'.encode()),'நன்றி🚀')
        self.assertNotIn('\u202e',d.display('hi\u202e'.encode()))

    def test_invalid_records(self):
        for bad in (b'0\t-', b'0\t-\tfoo\0', b'0\t0\t\0foo\0',b'0\t0\t\0\0bar\0',b'+3\t0\tfoo\0'):
            with self.assertRaises(ValueError):
                d.parse(bad)

    def test_size_limits(self):
        for raw in (b'0\t0\tx\0'*(d.MAX_FILES+1),b'x'*(d.MAX_BYTES+1)):
            with self.assertRaises(ValueError):
                d.parse(raw)

    def test_roles(self):
        for path in ('pkg/x_test.go','Tests/x.ts','x.spec.tsx','test_x.py','spec/x.rb'):
            self.assertEqual(d.classify(path),('test','x'))
        self.assertEqual(d.classify('x.js'),('code','x'))
        self.assertEqual(d.classify('tests/note.txt')[0],'other')

    def test_camelcase_pairs(self):
        for path in ('InvoiceTest.java','src/test/java/InvoiceTest.java','InvoiceTests.cs',
                     'InvoiceSpec.kt','TestInvoice.swift','InvoiceSpecs.kt','specs/Invoice.php'):
            with self.subTest(path=path):
                self.assertEqual(d.classify(path),('test','invoice'))
                raw=b'1\t0\tInvoice.java\0' + b'1\t0\t' + path.encode() + b'\0'
                self.assertEqual(d.report(d.parse(raw),'staged')['check'],0)
        for name in ('Contest.java','Inspector.java','testimony.cs','mytest.kt'):
            self.assertEqual(d.classify(name)[0],'code')

    def test_binary_test_does_not_pair(self):
        rows=d.parse(b'2\t0\tinvoice.ts\0-\t-\ttests/invoice.test.ts\0')
        self.assertEqual([r['kind'] for r in d.report(rows,'staged')['files']],['Check tests','Binary'])

    def test_private(self):
        data=d.report(d.parse(d.DEMO),'staged',True)
        for name in ('billing','invoice','receipt','service.md','card.png'):
            self.assertNotIn(name,json.dumps(data))
        self.assertEqual(data['check'],2)

    def test_payload_is_inert(self):
        filename=b'</script><script>alert(1)</script>.js'
        page=d.html(d.report(d.parse(b'1\t0\t'+filename+b'\0'),'staged'))
        self.assertNotIn('alert(1)',page)
        self.assertEqual(page.count('<script>'),1)
        self.assertIn(filename,base64.b64decode(re.search('data-snapshot="(.*?)"',page)[1]))
        self.assertNotIn('innerHTML',d.JS)

    def test_csp(self):
        page=d.html(d.report([],'test'))
        self.assertIn("default-src 'none'",page)
        self.assertIn("base-uri 'none'",page)
        self.assertIn("form-action 'none'",page)
        self.assertIn(d.digest(d.JS),page)
        self.assertIn(d.digest(d.CSS),page)
        self.assertNotIn('unsafe-',page)

    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            output=Path(tmp)/'change.html'
            args=['--demo','--html',str(output)]
            self.assertEqual(d.main(args),0)
            if os.name=='posix':
                self.assertEqual(stat.S_IMODE(output.stat().st_mode),0o600)
            output.write_text('existing')
            self.assertEqual(d.main(args),2)
            self.assertEqual(output.read_text(),'existing')
            self.assertEqual(d.main(['--demo','--html',str(output.with_suffix('.py'))]),2)

    def test_machine_output(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(d.main(['--demo','--json']),0)
        self.assertEqual(len(json.loads(stdout.getvalue())['files']),6)

    def test_demo_never_calls_git(self):
        with patch.object(d,'git_data') as read,contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(d.main(['--demo']),0)
            read.assert_not_called()


class ReaderTests(unittest.TestCase):
    def read(self, script, timeout=3):
        spawned=[]
        popen=subprocess.Popen
        def launch(*args,**kwargs):
            child=popen(*args,**kwargs)
            spawned.append(child)
            return child
        with patch.object(d,'MAX_BYTES',1024),patch.object(d.subprocess,'Popen',side_effect=launch):
            try:
                return d.bounded_read([sys.executable,'-IB','-c',script],os.environ,timeout)
            finally:
                self.assertEqual(len(spawned),1)
                self.assertIsNotNone(spawned[0].returncode)
                self.assertTrue(spawned[0].stdout.closed)

    def test_at_cap(self):
        self.assertEqual(self.read("import os; os.write(1,b'x'*1024)"),b'x'*1024)

    def test_overflow_kills_writer(self):
        with self.assertRaisesRegex(ValueError,'exceeds'):
            self.read("import os, threading; os.write(1,b'x'*1025); threading.Event().wait(8)")

    def test_timeout_reaps_writer(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.read("import threading; threading.Event().wait(8)",timeout=0.15)

    def test_nonzero_status(self):
        with self.assertRaises(subprocess.CalledProcessError) as cm:
            self.read("raise SystemExit(7)")
        self.assertEqual(cm.exception.returncode,7)


class GitTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        self.git('init','--quiet')
        self.path=self.root/'src.py'
        self.path.write_text('one\n')
        self.git('add','src.py')

    def git(self,*args):
        env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
        subprocess.run(['git','-c','user.name=Test','-c','user.email=demo@example.invalid',
                        '-c','commit.gpgsign=false','-c','core.hooksPath=/dev/null',*args],
                       check=True,cwd=self.root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)

    def test_first_staged(self):
        self.assertEqual(d.parse(d.git_data(self.root,True))[0]['plus'],1)

    def test_unstaged(self):
        self.path.write_text('new\ncontent\n')
        (self.root/'unused.py').write_text('unused\n')
        rows=d.parse(d.git_data(self.root))
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['plus'],rows[0]['minus']),(2,1))

    def test_base(self):
        self.git('commit','-m','demo')
        self.git('mv','src.py','renamed.py')
        self.assertEqual(d.parse(d.git_data(self.root,base='HEAD'))[0]['previous'],'src.py')

    def test_invalid_base(self):
        for rev in ('--describe','bad-revision',''):
            with self.assertRaises(ValueError):
                d.git_data(self.root,base=rev)

    def test_binary_staged(self):
        (self.root/'photo.png').write_bytes(b'\0photo')
        self.git('add','photo.png')
        self.assertEqual(sum(r['binary'] for r in d.parse(d.git_data(self.root,True))),1)


if __name__=='__main__':
    unittest.main()
