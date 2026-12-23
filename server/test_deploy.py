import tempfile, unittest, json
from pathlib import Path
from deploy import normalize_manifest,prepare_compose,DeployError
BASE=dict(enabled=True,name="example",hostname="example.example.com",container_port=80,access="private")
class Tests(unittest.TestCase):
    def test_opt_in(self):
        self.assertIsNone(normalize_manifest(dict(name="old"),"example.com"))
    def test_validation(self):
        for override in [dict(hostname="example.evil.com"),dict(host_port=22),dict(access="unknown"),dict(container_port=True),dict(extra=True)]:
            with self.subTest(override=override), self.assertRaises(DeployError): normalize_manifest(BASE|override,"example.com")
    def test_ports(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); (root/"compose.yml").write_text("services:\n  web:\n    image: nginx:alpine\n    ports: ['80:80']\n  db:\n    image: postgres:16\n    ports: ['5432:5432']\n")
            m=normalize_manifest(BASE,"example.com")
            out=prepare_compose(root,m,"wd-test","a"*40,18000)
            c=json.loads(out.read_text())
            self.assertEqual(c["services"]["web"]["ports"],["127.0.0.1:18000:80"])
            self.assertNotIn("ports",c["services"]["db"])
    def test_unsafe_compose(self):
        for entry in ["privileged: true","network_mode: host","volumes: ['/var/run/docker.sock:/socket']","env_file: /etc/shadow","build: {context: /}"]:
            with self.subTest(entry=entry),tempfile.TemporaryDirectory() as d:
                root=Path(d); (root/"compose.yml").write_text("services:\n  web:\n    image: nginx:alpine\n    "+entry+"\n")
                with self.assertRaises(DeployError): prepare_compose(root,normalize_manifest(BASE,"example.com"),"wd-test","a"*40,18000)
if __name__=="__main__": unittest.main()

