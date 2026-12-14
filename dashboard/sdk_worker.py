"""Keep a single SDK reader alive. Each reply is one complete JSON line."""
import json
import subprocess
import time
from threading import Event, Lock, Timer


class SDKWorker:
    def __init__(self, command, timeout=180):
        self.command = command
        self.timeout = timeout
        self.lock = Lock()
        self.process = None
        self.warm_after = 0

    def _stop(self):
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            process.stdout.close()

    def close(self):
        with self.lock:
            self._stop()

    def read(self, request, idle_only=False):
        if idle_only and (self.lock.locked() or time.monotonic() < self.warm_after):
            return None
        if not idle_only:
            self.warm_after = time.monotonic() + .35
        payload = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        with self.lock:
            if idle_only and time.monotonic() < self.warm_after:
                return None
            for attempt in range(2):
                if self.process is None or self.process.poll() is not None:
                    self._stop()
                    self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                process = self.process
                expired = Event()

                def expire():
                    expired.set()
                    process.kill()

                timer = Timer(self.timeout, expire)
                timer.daemon = True
                timer.start()
                try:
                    process.stdin.write(payload)
                    process.stdin.flush()
                    response = process.stdout.readline()
                    if not response:
                        raise EOFError("SDK reader disconnected")
                    data = json.loads(response)
                except (EOFError, OSError, ValueError) as error:
                    self._stop()
                    if expired.is_set():
                        raise TimeoutError("Mosaico took too long to read this request") from error
                    if attempt:
                        raise RuntimeError("Cannot read a response from Mosaico's SDK worker") from error
                    continue
                finally:
                    timer.cancel()
                if "service_error" in data:
                    self._stop()
                    raise RuntimeError(data["service_error"])
                if "error" in data:
                    raise ValueError(data["error"])
                if not idle_only:
                    self.warm_after = time.monotonic() + .35
                return data
