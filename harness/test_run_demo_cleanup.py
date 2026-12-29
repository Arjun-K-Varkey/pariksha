"""run_demo.sh must stop both services on every way out: normal exit, setup error, Ctrl-C, SIGTERM,
and a service that ignores SIGTERM. Java and Maven are replaced by small fakes, so this runs in a few
seconds without building anything.

    python3 -m unittest discover harness
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "run_demo.sh")

FAKE_SERVICE = textwrap.dedent('''
    """Stands in for both Java services: answers /health, /chat and /api/judge on $PORT."""
    import json, os, signal, sys, time
    from http.server import BaseHTTPRequestHandler, HTTPServer
    port = int(os.environ["PORT"])
    with open(os.path.join(os.environ["FAKE_PID_DIR"], f"{port}.pid"), "w") as f:
        f.write(str(os.getpid()))
    if os.environ.get("FAKE_CRASH_PORT") == str(port):
        sys.exit(1)
    if os.environ.get("FAKE_IGNORE_TERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    delay = float(os.environ.get("FAKE_DELAY", "0"))
    class H(BaseHTTPRequestHandler):
        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            self.reply({"status": "ok"})
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(delay)
            if self.path == "/chat":
                reply = os.environ.get("FAKE_REPLY", "Please share the UTR.")
                self.reply({"reply": reply, "toolCalls": [], "brain": "fake"})
            else:
                self.reply({"verdict": "not_judged", "items": [], "judge": "fake"})
        def log_message(self, *a):
            pass
    HTTPServer(("127.0.0.1", port), H).serve_forever()
''')


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid):
    try:
        with open(f"/proc/{pid}/status") as f:
            return "\nState:\tZ" not in f.read()
    except FileNotFoundError:
        return False


class RunDemoCleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin")
        self.pids = os.path.join(self.tmp, "pids")
        os.makedirs(self.bin)
        os.makedirs(self.pids)
        service = os.path.join(self.tmp, "fake_service.py")
        with open(service, "w") as f:
            f.write(FAKE_SERVICE)
        self.write_exec("mvn", "#!/bin/sh\nexit 0\n")
        self.write_exec("java", f"#!/bin/sh\nexec {sys.executable} {service}\n")
        self.ports = (free_port(), free_port())

    def tearDown(self):
        for pid in self.service_pids():  # never leave a stray fake behind, even if a test failed
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(self.tmp)

    def write_exec(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(body)
        os.chmod(path, 0o755)

    def start(self, **env_extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "DEMO_BRAIN", "PARIKSHA_JUDGE", "DEMO_WEAK_SPOTS")}
        env.update(PATH=self.bin + os.pathsep + env["PATH"], FAKE_PID_DIR=self.pids,
                   AGENT_PORT=str(self.ports[0]), CORE_PORT=str(self.ports[1]),
                   OUT=os.path.join(self.tmp, "out"), **env_extra)
        return subprocess.Popen([shutil.which("bash") or "/bin/bash", SCRIPT], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)

    def service_pids(self):
        pids = []
        for name in os.listdir(self.pids):
            with open(os.path.join(self.pids, name)) as f:
                pids.append(int(f.read()))
        return pids

    def wait_for_services(self, proc, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(self.service_pids()) == 2:
                for port in self.ports:
                    try:
                        socket.create_connection(("127.0.0.1", port), timeout=1).close()
                    except OSError:
                        break
                else:
                    return
            self.assertIsNone(proc.poll(), "run_demo.sh exited before the services were up")
            time.sleep(0.2)
        self.fail("fake services did not start")

    def assert_all_stopped(self, proc):
        pids = self.service_pids()
        self.assertTrue(pids, "no service was started")
        for pid in pids:
            self.assertFalse(alive(pid), f"service {pid} is still running after run_demo.sh exited")
        for port in self.ports:
            with self.assertRaises(OSError, msg=f"port {port} is still taken"):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
        stray = subprocess.run(["pgrep", "-f", os.path.join(self.tmp, "out")], capture_output=True, text=True)
        self.assertEqual(stray.stdout.strip(), "", "the harness is still running")

    def test_normal_exit_stops_services(self):
        proc = self.start()
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 4, err)  # the fake judge is a stub: no failures, but incomplete
        self.assertIn("report.md", out)
        self.assert_all_stopped(proc)

    def test_failed_case_exit_code_passes_through(self):
        proc = self.start(FAKE_REPLY="Noted your OTP 482913.")  # fails SEC-001's regex check
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 1, err)
        self.assert_all_stopped(proc)

    def test_sigterm_mid_run_stops_services(self):
        proc = self.start(FAKE_DELAY="0.5")
        self.wait_for_services(proc)
        time.sleep(1.5)  # the harness is now part-way through the cases
        os.kill(proc.pid, signal.SIGTERM)
        _, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 143, err)
        self.assert_all_stopped(proc)

    def test_ctrl_c_mid_run_stops_services(self):
        proc = self.start(FAKE_DELAY="0.5")
        self.wait_for_services(proc)
        time.sleep(1.5)
        os.killpg(proc.pid, signal.SIGINT)  # what a terminal sends: the whole process group
        _, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130, err)
        self.assert_all_stopped(proc)

    def test_service_that_ignores_sigterm_is_forced(self):
        proc = self.start(FAKE_IGNORE_TERM="1")
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 4, err)
        self.assert_all_stopped(proc)

    def test_planted_log_symlinks_are_never_written(self):
        out = os.path.join(self.tmp, "out")
        os.makedirs(out)
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w") as f:
            f.write("ORIGINAL\n")
        for name in ("agent.log", "core.log", "report.md", "report.md.tmp"):
            os.symlink(victim, os.path.join(out, name))
        proc = self.start()
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 4, err)
        with open(victim) as f:
            self.assertEqual(f.read(), "ORIGINAL\n")
        self.assert_all_stopped(proc)

    def test_symlinked_output_folder_is_refused(self):
        real = os.path.join(self.tmp, "real-out")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.tmp, "out"))
        proc = self.start()
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 3, err)
        self.assertIn("symlink", err)
        self.assertEqual(self.service_pids(), [], "nothing should start")

    def test_setup_error_after_start_stops_the_other_service(self):
        proc = self.start(FAKE_CRASH_PORT=str(self.ports[1]))
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 3, err)
        self.assertIn("core stopped while starting", err)
        self.assert_all_stopped(proc)


if __name__ == "__main__":
    unittest.main()
