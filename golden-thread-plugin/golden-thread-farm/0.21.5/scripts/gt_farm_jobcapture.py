import os
import sys
import codecs
import uuid


class Capture:
    """Thread safety: Calls to an instance of Capture are made from one thread."""

    def __init__(self, job_dir, scan=None, cap=1024 * 1024, vault=None):
        self.job_dir = job_dir
        self.scan = scan
        self.cap = cap
        self.vault = vault
        self.buffer = ""
        self.cut = False
        self.capture_failed = False
        self.closed = False
        self.result = None
        self.decoder = codecs.getincrementaldecoder("utf-8")()

    def _default_scan(self, text):
        current_dir = os.path.dirname(os.path.abspath(__file__))
        sys.path = [current_dir] + [p for p in sys.path if p != current_dir]

        import gt_farm_send
        res = gt_farm_send.secret_scanner(self.vault)
        if not res or not res[0]:
            raise RuntimeError("Scanner failed")
        gt_secrets, rules = res[0]
        return gt_secrets.scan_text(text, rules)

    def feed(self, chunk):
        if self.closed or self.cut or self.capture_failed:
            return
        try:
            if isinstance(chunk, bytes):
                text = self.decoder.decode(chunk, final=False)
            elif isinstance(chunk, str):
                text = self.decoder.decode(b"", final=True) + chunk
            else:
                raise TypeError("chunk must be str or bytes")

            self.buffer += text
            if len(self.buffer.encode("utf-8")) > self.cap:
                self.cut = True
                self.buffer = ""
        except SystemExit:
            raise
        except BaseException:
            self.capture_failed = True
            self.buffer = ""

    def _write_log(self, out_bytes):
        temp_path = os.path.join(self.job_dir, f".tmp_console_{uuid.uuid4().hex}")
        log_path = os.path.join(self.job_dir, "console.log")
        created = False
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(temp_path, flags, 0o600)
            created = True
            try:
                if hasattr(os, "fchmod"):
                    try:
                        os.fchmod(fd, 0o600)
                    except BaseException as e:
                        if isinstance(e, SystemExit):
                            raise
                written = 0
                to_write = len(out_bytes)
                while written < to_write:
                    n = os.write(fd, out_bytes[written:])
                    if n <= 0:
                        raise OSError("No progress writing to log file")
                    written += n
            finally:
                os.close(fd)
            os.link(temp_path, log_path)
        finally:
            if created:
                try:
                    os.unlink(temp_path)
                except BaseException as e:
                    if isinstance(e, SystemExit):
                        raise

    def close(self):
        if self.closed:
            return self.result
        self.closed = True

        redacted = False
        cut = self.cut
        capture_failed = self.capture_failed

        out_bytes = None

        try:
            if not capture_failed and not cut:
                try:
                    remaining = self.decoder.decode(b"", final=True)
                    if remaining:
                        self.buffer += remaining
                        if len(self.buffer.encode("utf-8")) > self.cap:
                            cut = True
                            self.cut = True
                            self.buffer = ""
                except BaseException as e:
                    if isinstance(e, SystemExit):
                        raise
                    capture_failed = True

            if not capture_failed:
                if cut:
                    out_bytes = b"[gt: console not stored: over the size limit]\n"
                else:
                    scanner = self.scan or self._default_scan
                    findings = scanner(self.buffer)

                    if not isinstance(findings, (list, tuple)):
                        raise ValueError("Scanner output must be list or tuple")
                    for item in findings:
                        if not isinstance(item, (list, tuple)) or not item:
                            raise ValueError("Finding item must be non-empty list or tuple")
                        if type(item[0]) is not int:
                            raise ValueError("Finding first element must be int")

                    if len(findings) > 0:
                        redacted = True
                        out_bytes = (
                            b"[gt: console not stored: it looked like it held a credential]\n"
                        )
                    else:
                        out_bytes = self.buffer.encode("utf-8")

        except SystemExit:
            raise
        except BaseException:
            capture_failed = True

        if capture_failed:
            redacted = False
            cut = False
            out_bytes = b"[gt: console not stored: capture failed]\n"

        try:
            self._write_log(out_bytes)
        except SystemExit:
            raise
        except BaseException:
            if not capture_failed:
                capture_failed = True
                redacted = False
                cut = False
                fail_bytes = b"[gt: console not stored: capture failed]\n"
                try:
                    self._write_log(fail_bytes)
                except SystemExit:
                    raise
                except BaseException:
                    pass

        self.result = {
            "redacted": redacted,
            "cut": cut,
            "capture_failed": capture_failed,
        }
        return self.result
