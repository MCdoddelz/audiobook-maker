import sys, os, io, time, faulthandler, threading; faulthandler.enable()
from pathlib import Path
sys.stdout.reconfigure(errors="replace")
mode=sys.argv[1]
src=Path("tests/windows_book.py").read_text(encoding="utf-8")
ns={}
exec(src[:src.index("def start()")], ns)
pdf=ns["scanned_book"]()
import tempfile
d=Path(tempfile.mkdtemp()); p=d/"upload"; p.write_bytes(pdf)
print(mode, ascii(str(p)))
if "onnx" in mode:
    from audiobook_maker.voices import CpuEngine; e=CpuEngine(); e.speak("Hello there.","af_heart",1.0)
if "torch" in mode: import torch
if "tess1" in mode: import tesserocr
def go():
    from audiobook_maker.book import read_book
    b=read_book(p,"Scan"); print("OK",ascii(b.chapters[0].paragraphs))
if "thread" in mode:
    t=threading.Thread(target=go); t.start(); t.join()
else: go()
