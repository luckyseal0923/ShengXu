"""Read a single PDF or Office document in a short-lived, bounded process."""
from io import BytesIO
import json
import re
import sys
from zipfile import ZipFile

MAX_TEXT = 24000
MAX_XML = 16 * 1024 * 1024


def clean(text):
    return " ".join(text.replace("\x00", " ").split()).strip()


def pdf_pages(raw):
    from pypdf import PdfReader
    if b"%PDF-" not in raw[:1024]:
        raise ValueError
    pdf = PdfReader(BytesIO(raw))
    if pdf.is_encrypted:
        raise ValueError
    for page in pdf.pages:
        lines = [clean(line) for line in (page.extract_text() or "").splitlines()]
        yield [s for s in lines if s], []


def office_pages(raw, kind):
    from defusedxml.ElementTree import fromstring
    with ZipFile(BytesIO(raw)) as doc:
        if len(doc.infolist()) > 5000 or "[Content_Types].xml" not in doc.namelist():
            raise ValueError
        budget = MAX_XML

        def xml(path):
            nonlocal budget
            info = doc.getinfo(path)
            if info.file_size > budget:
                raise ValueError
            budget -= info.file_size
            return fromstring(doc.read(info), forbid_dtd=True)

        if kind == "docx":
            root = xml("word/document.xml")
            for p in root.iterfind(".//{*}p"):
                text = clean("".join(t.text or "" for t in p.iterfind(".//{*}t")))
                if not text:
                    continue
                style = p.find("./{*}pPr/{*}pStyle")
                title = style is not None and any(re.match(r"heading|title|標題", v, re.I)
                                                  for v in style.attrib.values())
                yield [text], [text] if title else []
        else:
            links = {rel.get("Id"):rel.get("Target", "") for rel in xml("ppt/_rels/presentation.xml.rels")}
            for slide in xml("ppt/presentation.xml").iterfind("./{*}sldIdLst/{*}sldId"):
                key = next(v for k,v in slide.attrib.items() if k.endswith("}id"))
                target = links[key].removeprefix("/ppt/")
                if not re.fullmatch(r"slides/slide[0-9]+\.xml",target):
                    raise ValueError
                root = xml("ppt/"+target)
                if root.get("show") in ("0","false"):
                    continue
                lines = [clean("".join(t.text or "" for t in p.iterfind(".//{*}t")))
                         for p in root.iterfind(".//{*}p")]
                lines = [s for s in lines if s]
                yield lines, lines[:1]


def extract(raw, kind):
    pages = pdf_pages(raw) if kind=="pdf" else office_pages(raw,kind)
    lines, headings, size, truncated = [], [], 0, False
    for index, (page, titles) in enumerate(pages):
        if kind == "pdf" and index >= 100:
            truncated = True
            break
        for line in page:
            if size + len(line) + 1 > MAX_TEXT:
                lines.append(line[:max(0,MAX_TEXT-size)])
                truncated = True
                break
            lines.append(line)
            size += len(line) + 1
            if len(line)<=90 and (line in titles or (kind=="pdf" and line==page[0]) or
                    re.match(r"^(?:議題|議程|討論事項|提案|案由|第.{1,5}案|[一二三四五六七八九十0-9]+[、.．])",line)):
                headings.append(line)
        if truncated:
            break
    text = "\n".join(lines).strip()
    if not text:
        raise ValueError
    terms = re.findall(r"(?<![A-Za-z0-9])[A-Z][A-Za-z0-9./+-]{1,29}(?![A-Za-z0-9])|[「『【][^」』】\n]{2,25}[」』】]",text)
    terms = [t.strip("「『【」』】./+-") for t in terms if re.search(r"[A-Z].*[A-Z]|[「『【]",t)]
    return {"text":text, "outline":"\n".join(dict.fromkeys(headings))[:3000],
            "terms":"、".join(dict.fromkeys(terms))[:1500], "truncated":truncated}


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,)*2)
        resource.setrlimit(resource.RLIMIT_CPU,(12,12))
    result = extract(sys.stdin.buffer.read(),sys.argv[1])
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))
