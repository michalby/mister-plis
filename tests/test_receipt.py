"""The protocol on a thermal receipt printer: the layout, the PWG raster it is sent as, and IPP over the network and
over a USB serial line."""

from __future__ import annotations

import http.server
import os
import struct
import threading

import pytest

from mister_plis import receipt
from mister_plis.errors import ToolError
from mister_plis.receipt import Place, Receipt, ReceiptPrinter, encode_pwg, ipp_parse, render, section_from

OUTPUTS = [{"kind": "metric", "label": "Weigh out", "value": "2.922", "unit": "g", "highlight": True},
           {"kind": "metric", "label": "Final volume", "value": "500", "unit": "mL"},
           {"kind": "html", "html": "<p>Dissolve <strong>2.922 g</strong> NaCl in water.</p>"},
           {"kind": "alert", "level": "info", "html": "<p>Just so you know.</p>"},
           {"kind": "alert", "level": "warning", "html": "<p>Wear gloves.</p>"}]


def _decode_pwg(data: bytes) -> tuple[int, int, list[bytes]]:
    """The test's own reader of what encode_pwg wrote: (width, height, rows; 1 bits = black)."""
    assert data[:4] == b"RaS2" and data[4:13] == b"PwgRaster"
    hdr = data[4:4 + 1796]
    w, h = struct.unpack_from(">II", hdr, 372)
    bpl = struct.unpack_from(">I", hdr, 392)[0]
    assert struct.unpack_from(">I", hdr, 384)[0] == 1 and struct.unpack_from(">II", hdr, 276) == (203, 203)
    rows, i = [], 4 + 1796
    while len(rows) < h:
        repeat = data[i] + 1
        i += 1
        row = bytearray()
        while len(row) < bpl:
            n = data[i]
            i += 1
            if n < 128:
                row += bytes([data[i]]) * (n + 1)
                i += 1
            else:
                k = 257 - n
                row += data[i:i + k]
                i += k
        rows += [bytes(row)] * repeat
    assert i == len(data)
    return w, h, rows


def test_a_section_shows_the_main_numbers_the_recipe_and_warnings():
    s = section_from("NaCl 100 mM", "Solution & dilution", OUTPUTS, [], everything=False)
    assert s.big == [("Weigh out", "2.922 g")] and not s.small
    assert s.text == [[("Dissolve ", False), ("2.922 g", True), (" NaCl in water.", False)]]
    assert s.warnings == ["Wear gloves."]  # an info note isn't worth the paper
    assert section_from("x", "", OUTPUTS, [], everything=True).small == [("Final volume", "500 mL")]
    # a tool without a highlighted number or a recipe: everything it has, rather than nothing
    only = section_from("x", "", [{"kind": "metric", "label": "pH", "value": "7.4"}], [], everything=False)
    assert only.small == [("pH", "7.4")]


def test_the_receipt_is_as_long_as_its_content_and_fits_the_paper():
    nacl = Place("71", "Sodium chloride", "G", "General cabinet")
    one = Receipt("Buffer", "2026-12-14", "Ola", [section_from("NaCl", "", OUTPUTS, [nacl], False)])
    two = Receipt("Buffer", "", "", [section_from("NaCl", "", OUTPUTS, [nacl], False),
                                     section_from("NaCl again", "", OUTPUTS, [nacl], False)])
    assert [p.no for p in two.fetch_list()] == ["71"]  # one container, fetched once
    a, b = render(one), render(two)
    assert a.mode == "1" and a.width == 384 and b.height > a.height > 200
    assert render(one, 576).width == 576
    assert render(Receipt("Buffer", sections=one.sections, fetch=False)).height < a.height
    long = Receipt("Long", sections=[section_from("x", "", [{"kind": "html", "html": "<p>word </p>" * 1000}], [], False)])
    with pytest.raises(ToolError, match="1.5 m"):  # well before the 2 m at which a printer stops the page
        render(long)
    assert receipt.MAX_HEIGHT / receipt.DPI * 25.4 < 2000


def test_pwg_raster_round_trip():
    img = render(Receipt("Buffer", sections=[section_from("NaCl", "", OUTPUTS, [], False)]))
    w, h, rows = _decode_pwg(encode_pwg(img))
    assert (w, h) == img.size
    black = img.convert("L").point(lambda v: 255 if v < 128 else 0).convert("1")  # PIL "1": a set bit is white
    assert b"".join(rows) == black.tobytes()


class _FakeIpp(http.server.BaseHTTPRequestHandler):
    seen: list = []
    busy = 0

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _FakeIpp.seen.append((self.path, body))
        op = struct.unpack(">H", body[2:4])[0]
        status = 0
        if op == 2 and _FakeIpp.busy:
            _FakeIpp.busy -= 1
            status = 0x0507
        out = struct.pack(">BBHI", 2, 0, status, 1) + b"\x01"
        for tag, name, value in ((0x47, "attributes-charset", b"utf-8"), (0x42, "printer-name", b"Test receipt"),
                                 (0x23, "printer-state", struct.pack(">i", 3)), (0x44, "printer-state-reasons", b"none")):
            out += struct.pack(">BH", tag, len(name)) + name.encode() + struct.pack(">H", len(value)) + value
        out += b"\x03"
        self.send_response(200)
        self.send_header("Content-Type", "application/ipp")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_print_and_check_over_the_network(tmp_path, monkeypatch):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeIpp)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(receipt.time, "sleep", lambda s: None)
    try:
        p = ReceiptPrinter(tmp_path)
        assert not p.info()["configured"]
        with pytest.raises(ToolError, match="No receipt printer"):
            p.check()
        p.update({"connection": "network", "address": f"127.0.0.1:{srv.server_port}", "darkness": 20, "speed": 1})
        assert p.info()["configured"] and p.check() == "Test receipt: ready"
        _FakeIpp.seen.clear()
        _FakeIpp.busy = 3  # busy with another print at first: tried again
        img = render(Receipt("Buffer", sections=[section_from("NaCl", "", OUTPUTS, [], False)]))
        assert p.print(img, "Buffer", "Ola") == "Sent to the receipt printer."
        assert len(_FakeIpp.seen) == 4
        _FakeIpp.busy = 10**6  # busy for good: given up after BUSY_WAIT, with a message
        clock = iter(range(0, 10**6, 50))
        monkeypatch.setattr(receipt.time, "monotonic", lambda: next(clock))
        with pytest.raises(ToolError, match="still busy"):
            p.print(img, "Buffer", "Ola")
        _FakeIpp.busy = 0
        path, body = _FakeIpp.seen[-1]
        assert path == "/ipp/print" and b"image/pwg-raster" in body and b"print-darkness" in body and b"Ola" in body
        doc = body[body.index(b"RaS2"):]
        assert _decode_pwg(doc)[:2] == img.size
    finally:
        srv.shutdown()


def test_settings_are_checked_and_kept(tmp_path):
    p = ReceiptPrinter(tmp_path)
    for bad in ({"connection": "bluetooth"}, {"address": "a b"}, {"paper_mm": 57}, {"darkness": 80}, {"usb_port": "; rm"}):
        with pytest.raises(ToolError):
            p.update(bad)
    p.update({"connection": "usb", "usb_port": "/dev/cu.usbserial-0001", "paper_mm": 80})
    s = ReceiptPrinter(tmp_path).settings()
    assert (s.connection, s.usb_port, s.dots) == ("usb", "/dev/cu.usbserial-0001", 576)
    (tmp_path / "receipt_printer.json").write_text('{"paper_mm": 33, "darkness": 10}')
    s = p.settings()  # a value this version doesn't take: its default, the rest kept
    assert (s.paper_mm, s.darkness) == (58, 10)


@pytest.mark.skipif(os.name != "posix", reason="a pty stands in for the USB serial port")
def test_print_over_usb_through_the_serial_tunnel(tmp_path):
    import pty
    import tty

    master, slave = pty.openpty()
    tty.setraw(master)
    got = {}

    def printer():  # the firmware's side of the tunnel
        buf = b""

        def line():
            nonlocal buf
            while b"\n" not in buf:
                buf += os.read(master, 4096)
            ln, _, buf = buf.partition(b"\n")
            return ln.strip()

        while (ln := line()) != b"PING":
            pass
        os.write(master, b"boot noise\r\nPONG thermal 1.0.0\n")
        while not (ln := line()).startswith(b"IPP "):
            pass
        n = int(ln.split()[1])
        os.write(master, b"GO 512\n")
        body = b""
        while len(body) < n:
            want = min(512, n - len(body))
            while len(buf) < want:
                buf += os.read(master, 4096)
            body, buf = body + buf[:want], buf[want:]
            os.write(master, b"+\n")
        got["body"] = body
        answer = struct.pack(">BBHI", 2, 0, 0, 1) + b"\x03"
        os.write(master, f"IPPR {len(answer)}\n".encode() + answer)

    t = threading.Thread(target=printer, daemon=True)
    t.start()
    p = ReceiptPrinter(tmp_path)
    p.update({"connection": "usb", "usb_port": os.ttyname(slave)})
    img = render(Receipt("Buffer", sections=[section_from("NaCl", "", OUTPUTS, [], False)]))
    assert p.print(img, "Buffer") == "Sent to the receipt printer."
    t.join(5)
    assert ipp_parse(got["body"][:got["body"].index(b"RaS2")])[0] == 2  # Print-Job
    os.close(master)
    os.close(slave)


def test_receipt_api(client):
    item = {"tool_id": "toy-calc", "params": {"compound": "salt", "conc": 150, "conc__unit": "mM", "volume": 1, "volume__unit": "L"},
            "heading": "Salt", "outputs": OUTPUTS}
    r = client.post("/api/receipt/reagents", json={"items": [item, {"tool_id": "toy-calc", "params": {}, "reagent": "#999999"}]})
    assert r.status_code == 200, r.text
    assert [i["query"] for i in r.json()["items"]] == ["Salt", "#999999"]
    r = client.post("/api/receipt/preview.png", json={"title": "Buffer", "items": [{**item, "places": [{"no": "7", "name": "Salt"}]}]})
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.post("/api/receipt/preview.png", json={"items": []}).status_code == 422
    assert client.post("/api/receipt/printer", json={"connection": "nope"}).status_code == 422
    assert client.post("/api/receipt/printer", json={"connection": "", "paper_mm": 58}).json()["configured"] is False
    r = client.post("/api/receipt/print", json={"title": "Buffer", "items": [item]})
    assert r.status_code == 422 and "No receipt printer" in r.json()["error"]
    page = client.get("/settings")
    assert "Receipt printer" in page.text and 'id="receipt-panel"' in page.text


def test_a_result_receipt_prints_the_marked_table_columns():
    """outputs.Table(receipt=...) marks the columns to pipette from (in the tool's order and short headings); a
    receipt of one result prints them as a table with a tick box per row, the decimals of a column lined up."""
    import pandas as pd

    from mister_plis import outputs as O

    df = pd.DataFrame({"Sample": ["WT 1", "a very long sample name indeed"], "n": [2, 1], "µg/µL": [1.572, 0.277],
                       "Sample for 10 µg [µL]": [6.4, 36.1], "+ buffer [µL]": [43.6, 14.0]})
    table = O.Table(df, title="Samples", download="", receipt={"Sample": "", "Sample for 10 µg [µL]": "Sample µL",
                                                  "+ buffer [µL]": "Buffer µL", "gone": "x"}).render(None, None)
    assert table["receipt"] == [{"index": 0, "label": "Sample"}, {"index": 3, "label": "Sample µL"},
                                {"index": 4, "label": "Buffer µL"}]
    assert "receipt" not in O.Table(df, download="").render(None, None)
    outputs = [{"kind": "metric", "label": "R²", "value": "0.999", "highlight": True, "receipt": False},
               {"kind": "metric", "label": "Final concentration", "value": "0.2", "unit": "µg/µL", "raw": 0.2, "highlight": True},
               table]
    s = section_from("Chlorophyll", "", outputs, [], everything=False, decimal=",")
    assert s.big == [("Final concentration", "0,2 µg/µL")]  # R² is for the screen, not the bench
    (g,) = s.tables
    assert g.headers == ["Sample", "Sample µL", "Buffer µL"] and g.rows[1][1:] == ["36,1", "14,0"]
    single = render(Receipt("Chlorophyll", "", "", [s], fetch=False, single=True))
    numbered = render(Receipt("Chlorophyll", "", "", [s, s], fetch=False))
    assert 300 < single.height < numbered.height / 1.5
