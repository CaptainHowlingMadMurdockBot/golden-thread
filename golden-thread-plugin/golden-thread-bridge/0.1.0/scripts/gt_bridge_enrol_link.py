#!/usr/bin/env python3
"""gt_bridge_enrol_link: show an enrolment bundle to a phone as a QR code of <page-url>#gt-enrol=<base64url bundle>.

The link is the secret: anyone holding it (or a photo of the QR) can enrol. So this script never prints the bundle,
its base64url or the link, only the QR itself and one instruction line, and only when asked with --show:

    gt_bridge_enrol_link.py --bundle FILE --page-url URL               dry run: checks everything, shows nothing
    gt_bridge_enrol_link.py --bundle FILE --page-url URL --show        QR in this terminal for --seconds, then cleared
    gt_bridge_enrol_link.py --bundle FILE --page-url URL --show --svg OUT   QR written to OUT (mode 600, new file)

The fragment (after #) is never sent to the page's server by a browser. The bundle file must be a regular file (not a
symlink) of mode 600 or narrower and at most 8192 bytes; the page URL https (or http on localhost). One QR code
(version 20, level M) carries at most 666 bytes, so the whole link must fit that. --show refuses when stdout is not
a terminal: a QR written into a log or a pipe is the secret written down.
Exit codes: 0 ok, 2 refused (usage, page URL, no terminal, SVG exists), 3 bundle not found, 4 bad bundle (mode,
size, empty, link too large for one QR code), 130 interrupted (the screen is still cleared).
"""
import argparse, base64, ipaddress, os, stat, sys, time
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_bridge_qr as qr  # noqa: E402

CAP = 8192
FRAGMENT_KEY = "gt-enrol"
CLEAR = "\x1b[2J\x1b[3J\x1b[H"           # clear the screen and the scrollback, cursor home
WARNING = ("WARNING: anyone who scans or photographs this QR code can enrol as you. Show it only to your own phone, "
           "with nobody watching and no camera or screen recording running.")
LOCAL_HOSTS = {"localhost"}


class Refused(Exception):
    def __init__(self, msg, rc):
        super().__init__(msg)
        self.rc = rc


def build_link(page_url, bundle):
    return page_url + "#" + FRAGMENT_KEY + "=" + base64.urlsafe_b64encode(bundle).rstrip(b"=").decode("ascii")


def check_page_url(url):
    """None if the page URL is acceptable, else why not."""
    if not url or any(ord(c) < 0x21 or ord(c) == 0x7F or ord(c) > 0x7E for c in url):
        return "the page URL is empty or holds spaces, control or non-ASCII characters"
    if "#" in url:
        return "the page URL must not have a fragment (#...): the enrolment fragment is added here"
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        u.port                                                      # noqa: B018 -- raises on a bad port
    except ValueError:
        return "the page URL does not parse"
    if not host:
        return "the page URL has no host"
    if u.scheme == "https":
        return None
    if u.scheme == "http":
        local = host in LOCAL_HOSTS
        try:
            local = local or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if local:
            return None
        return "the page URL must be https (http only on localhost)"
    return "the page URL must be https (http only on localhost)"


def read_bundle(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise Refused("bundle not found: " + path, 3)
    except OSError as e:
        raise Refused(f"bundle cannot be read: {e.strerror}", 4)
    if stat.S_ISLNK(st.st_mode):
        raise Refused("the bundle is a symlink: give the file itself", 4)
    if not stat.S_ISREG(st.st_mode):
        raise Refused("the bundle is not a regular file", 4)
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        raise Refused(f"the bundle's mode {mode:03o} is wider than 600: run `chmod 600` on it (and ask whether "
                      "anyone else could have read it)", 4)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as e:
        raise Refused(f"bundle cannot be opened: {e.strerror}", 4)
    try:
        chunks, total = [], 0
        while total <= CAP:
            b = os.read(fd, CAP + 1 - total)
            if not b:
                break
            chunks.append(b)
            total += len(b)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > CAP:
        raise Refused(f"the bundle is over {CAP} bytes: refused", 4)
    if not data:
        raise Refused("the bundle is empty", 4)
    return data


def write_svg(path, svg):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, svg.encode("utf-8"))
    finally:
        os.close(fd)


def seconds(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("a whole number of seconds")
    if not 1 <= n <= 600:
        raise argparse.ArgumentTypeError("between 1 and 600")
    return n


def parser():
    p = argparse.ArgumentParser(
        prog="gt_bridge_enrol_link.py",
        description="Show an enrolment bundle to the phone as a QR code of <page-url>#gt-enrol=<base64url>. Without "
                    "--show it is a dry run. Never prints the bundle or the link: " + WARNING)
    p.add_argument("--bundle", required=True, help="the bundle file (regular file, mode 600 or narrower, <= 8192 bytes)")
    p.add_argument("--page-url", required=True, help="the Mission Control page, https (http only on localhost)")
    p.add_argument("--show", action="store_true", help="really show it (default: dry run)")
    p.add_argument("--seconds", type=seconds, default=60, help="show it for at most this long, then clear (1-600, default 60)")
    p.add_argument("--svg", metavar="PATH", help="with --show: write the QR as SVG to this new file (mode 600) instead")
    return p


def origin(url):
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def main(argv=None, out=None, err=None, isatty=None, sleep=time.sleep):
    out = out or sys.stdout
    err = err or sys.stderr
    a = parser().parse_args(argv)
    isatty = isatty or out.isatty
    try:
        why = check_page_url(a.page_url)
        if why:
            raise Refused(why, 2)
        bundle = read_bundle(a.bundle)
        link = build_link(a.page_url, bundle)
        try:
            code = qr.encode(link)
        except qr.PayloadTooLarge:
            room = (qr.MAX_BYTES - len(a.page_url) - len(FRAGMENT_KEY) - 2) * 3 // 4
            raise Refused(f"the link would be {len(link)} bytes; one QR code holds at most {qr.MAX_BYTES}. This bundle "
                          f"is {len(bundle)} bytes; with this page URL a bundle may be about {max(room, 0)} bytes", 4)
        if a.svg and os.path.lexists(a.svg):
            raise Refused(f"{a.svg} exists: remove it first (never overwritten)", 2)
        if not a.show:
            what = (f"would write the QR as SVG to {a.svg} (mode 600)" if a.svg else
                    f"would show the QR here for at most {a.seconds} s, then clear the screen")
            out.write(f"dry run: bundle ok ({len(bundle)} bytes, mode 600 or narrower); the link for {origin(a.page_url)} "
                      f"is {len(link)} bytes, QR version {code.version} ({code.size}x{code.size}). It {what}. "
                      f"Nothing was shown. Run again with --show to do it.\n{WARNING}\n")
            return 0
        if a.svg:
            write_svg(a.svg, qr.render_svg(code))
            out.write(f"{WARNING}\nSVG written to {a.svg} (mode 600): open it only on this Mac, scan it with the phone, "
                      "then delete it.\n")
            return 0
        if not isatty():
            raise Refused("--show needs a terminal: stdout is a pipe or a file, and a QR written there is the secret "
                          "written down (use --svg PATH instead)", 2)
    except Refused as e:
        err.write(f"gt_bridge_enrol_link: {e}\n")
        return e.rc
    rc = 0
    try:
        out.write(WARNING + "\n")
        out.write(qr.render_terminal(code))
        out.write(f"Scan with the phone's camera and open the link; this clears in {a.seconds} s (Ctrl-C clears now).\n")
        out.flush()
        sleep(a.seconds)
    except KeyboardInterrupt:
        rc = 130
    finally:
        out.write(CLEAR)
        out.flush()
    return rc


if __name__ == "__main__":
    sys.exit(main())
