"""Read a single PDF or Office document in a short-lived, bounded process."""
from io import BytesIO
from collections import Counter
import json
import re
import sys
import unicodedata
from zipfile import ZipFile

MAX_TEXT = 24000
MAX_XML = 16 * 1024 * 1024

# Preserve spaces inside phrases. Never derive provider hints from free-text
# notes or the document at send time: deleting a suggested term must stick.
_SPLIT = re.compile(r"[\n\r,;，；、|]+")
_PRIVATE = re.compile(
    r"姓名|病人|患者|病歷|床號|身分證|身份證|住址|手機|電話|生日|聯絡人|個案編號|"
    r"先生|小姐|女士|家屬|個資|密碼|帳號|病床|@|https?://|www\.|"
    r"patient|password|medical record|(?:\d[\s./-]*){5}|[A-Za-z]\d{9}", re.I)
_NAME = re.compile(
    r"[陳林黃張李王吳劉蔡楊許鄭謝郭洪邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余趙盧梁顏柯孫魏戴范方宋鄧杜傅侯曹溫薛丁馬董唐藍石蔣古連馮程湯田邵金白龍萬段雷錢翁饒卓顧嚴蕭龔毛范]\s*[\u4e00-\u9fff]{1,2}(?:醫師|護理師|主任)?$"
    r"|[A-Z][a-z]+(?: [A-Z][a-z]+){1,3}$")
_TECHNICAL = re.compile(
    r"[\u4e00-\u9fff]{2,12}(?:症候群|系統|平台|中心|委員會|小組|團隊|方案|指標|"
    r"流程|評估|量表|模式|計畫|專案|療法|技術|治療|照護|導管|感染|通路|醫學|學會|指南|訓練|管理)")


def candidates(value):
    seen = set()
    for item in _SPLIT.split(value):
        term = clean(unicodedata.normalize("NFKC",item)).strip("「」『』【】")
        if (not 2 <= len(term) <= 48 or not any(c.isalpha() for c in term)
                or _PRIVATE.search(term) or (_NAME.fullmatch(term) and term not in ("高血壓","高血脂","高血糖"))
                or not re.fullmatch(r"[\w .+()/&α-ωΑ-Ω-]+",term)
                or term.casefold() in seen):
            continue
        seen.add(term.casefold())
        yield term


def keyterms(value):
    # UTF-8 bytes plus a separator per term conservatively budget for 500 tokens.
    selected, remaining = [], 440
    for term in candidates(value):
        cost = len(term.encode("utf-8")) + 1
        if cost <= remaining:
            selected.append(term)
            remaining -= cost
        if len(selected) == 50:
            break
    return selected


def suggested_terms(text):
    # Extract visible candidates only. Do not send source lines to a model.
    pattern = re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z]*[A-Z][A-Za-z0-9./+-]{0,27}[A-Z][A-Za-z0-9./+-]{0,12}(?![A-Za-z0-9])"
        r"|[A-Z][a-z]{2,24}(?= (?:technique|method|protocol|score|scale)\b)"
        r"|[「『【][^」』】\n]{2,25}[」』】]"
        r"|周邊置入中心靜脈導管|經周邊靜脈置入中心靜脈導管|中心靜脈導管|周邊靜脈導管|"
        r"導管相關血流感染|靜脈輸液治療|靜脈輸液|導管照護|血管通路|超音波導引|無菌技術|感染管制")
    found = []
    for line in text.splitlines():
        if _PRIVATE.search(line):
            continue
        # Short topic labels and Chinese glosses immediately before acronyms.
        for part in re.split(r"[，、；：。:;|\t]|[（(](?=[A-Z])", line):
            label = re.sub(r"^[一二三四五六七八九十0-9.．\s•-]+","",part).strip()
            if _TECHNICAL.fullmatch(label) and not re.search(r"本次|討論|如何|是否|建議|需要|進行|成立|的",label):
                found.append(label)
        for match in pattern.finditer(line):
            word = match.group().strip("「『【」』】./+-")
            if not _SPLIT.search(word):
                found.append(word)
    # Prefer recurring terms when the meeting has many candidates.
    ranked = Counter(found).most_common()
    terms = []
    for term in candidates("、".join(word for word,_ in ranked)):
        if len("、".join([*terms,term])) > 1500:
            break
        terms.append(term)
    return "、".join(terms)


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
    return {"text":text, "outline":"\n".join(dict.fromkeys(headings))[:3000],
            "terms":suggested_terms(text), "truncated":truncated}


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,)*2)
        resource.setrlimit(resource.RLIMIT_CPU,(12,12))
    result = extract(sys.stdin.buffer.read(),sys.argv[1])
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))
