"""Build a .docx from a small Markdown-like spec, reusing an example .docx as the template.

The template's header (name and contact line), margins, styles and bullet numbering
are kept. Only the body is replaced. Each kind of line in the spec copies the
paragraph formatting of a matching "prototype" paragraph found in the template.

Spec syntax (one paragraph per line):
    # Education                       section heading       (style "Section Head")
    ## Org, Dept || Aug 2019 - Dec 2025  entry line: bold left part, tab, date
    ### Pipeline Development          centered bold sub-heading
    - bullet text                     bullet                (style "List Paragraph")
    - Award name || Mar 2025          bullet with a right-aligned date
    + **Programming:** Python, R      skills line           (style "Heading 3")
    plain text                        normal paragraph
    (empty line)                      empty spacer paragraph
**bold** works inside any line. In a cover letter spec, every non-empty line is
a paragraph and empty lines are ignored (the template's spacing is used).
"""

import copy
import re

import docx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

KINDS = ("section", "entry", "center", "bullet", "bullet_tab", "skill", "normal", "blank")


def _style(p):
    return p.style.name if p.style is not None else ""


def _classify(p):
    """Say which spec kind an example paragraph is a prototype for."""
    style, text = _style(p), p.text
    if style == "Section Head":
        return "section"
    if style == "Heading 3":
        return "skill"
    if style == "List Paragraph":
        if not text.strip():
            return None
        return "bullet_tab" if "\t" in text else "bullet"
    if not text.strip():
        return "blank"
    if "\t" in text:
        return "entry"
    if p.paragraph_format.alignment == 1:  # centered
        return "center"
    return "normal"


def _run_props(p):
    """Return (plain_rPr, bold_rPr) copied from the prototype paragraph's runs."""
    plain = bold = None
    for r in p.runs:
        if not r.text.strip():
            continue
        rpr = r._r.find(qn("w:rPr"))
        if r.bold and bold is None:
            bold = rpr
        elif not r.bold and plain is None:
            plain = rpr
    return plain, bold


def _strip_bold(rpr):
    for tag in ("w:b", "w:bCs"):
        for el in rpr.findall(qn(tag)):
            rpr.remove(el)
    return rpr


class Template:
    def __init__(self, path):
        self.doc = docx.Document(path)
        self.protos = {}
        for p in self.doc.paragraphs:
            kind = _classify(p)
            if kind and kind not in self.protos:
                ppr = p._p.find(qn("w:pPr"))
                self.protos[kind] = (copy.deepcopy(ppr), *map(
                    lambda e: copy.deepcopy(e) if e is not None else None, _run_props(p)))
        # Fall back for any kind the template lacks.
        if "bullet_tab" not in self.protos and "bullet" in self.protos:
            self.protos["bullet_tab"] = self.protos["bullet"]
        for kind in KINDS:
            self.protos.setdefault(kind, self.protos.get("normal", (None, None, None)))

    def clear_body(self):
        body = self.doc.element.body
        for el in list(body):
            if el.tag != qn("w:sectPr"):
                body.remove(el)

    def add(self, kind, text):
        ppr, plain_rpr, bold_rpr = self.protos[kind]
        body = self.doc.element.body
        p_el = body.makeelement(qn("w:p"), {})
        if ppr is not None:
            p_el.append(copy.deepcopy(ppr))
        body.insert(len(body) - 1, p_el)  # keep sectPr last
        para = Paragraph(p_el, self.doc._body)

        segments = _segments(text)
        if kind == "entry":
            # Left of "||" is bold, right of it is the date after a tab.
            left, _, right = text.partition("||")
            segments = _segments(f"**{left.strip()}**") if "**" not in left else _segments(left.strip())
            if right.strip():
                segments += [("\t" + right.strip(), False)]
        elif kind == "bullet_tab":
            left, _, right = text.partition("||")
            segments = _segments(left.strip()) + [("\t" + right.strip(), False)]
        for seg, is_bold in segments:
            run = para.add_run()
            base = bold_rpr if (is_bold and bold_rpr is not None) else plain_rpr
            if base is None:
                base = bold_rpr
            if base is not None:
                rpr = copy.deepcopy(base)
                if not is_bold:
                    _strip_bold(rpr)
                run._r.insert(0, rpr)
            if is_bold:
                run.bold = True
            _add_text(run, seg)
        return para

    def save(self, path):
        self.doc.save(path)


def _add_text(run, text):
    parts = text.split("\t")
    for i, part in enumerate(parts):
        if i:
            run.add_tab()
        if part:
            t = run._r.makeelement(qn("w:t"), {})
            t.text = part
            t.set(qn("xml:space"), "preserve")
            run._r.append(t)


def _segments(text):
    """Split '**bold** plain' markup into [(text, is_bold), ...]."""
    out = []
    for i, chunk in enumerate(re.split(r"\*\*", text)):
        if chunk:
            out.append((chunk, i % 2 == 1))
    return out or [("", False)]


def parse_resume_spec(spec_text):
    items = []
    for raw in spec_text.splitlines():
        line = raw.rstrip()
        if line.startswith("<!--"):
            continue
        if not line.strip():
            items.append(("blank", ""))
        elif line.startswith("### "):
            items.append(("center", line[4:].strip()))
        elif line.startswith("## "):
            items.append(("entry", line[3:].strip()))
        elif line.startswith("# "):
            items.append(("section", line[2:].strip()))
        elif line.startswith("- "):
            items.append(("bullet_tab" if "||" in line else "bullet", line[2:].strip()))
        elif line.startswith("+ "):
            items.append(("skill", line[2:].strip()))
        else:
            items.append(("normal", line.strip()))
    # Trim leading/trailing blanks and collapse runs of blanks.
    out = []
    for kind, text in items:
        if kind == "blank" and (not out or out[-1][0] == "blank"):
            continue
        out.append((kind, text))
    while out and out[-1][0] == "blank":
        out.pop()
    return out


def parse_cover_spec(spec_text):
    """Each non-empty line is one paragraph (write each paragraph on a single line)."""
    return [("normal", line.strip()) for line in spec_text.splitlines()
            if line.strip() and not line.strip().startswith("<!--")]


def build(template_path, spec_text, out_path, kind):
    tpl = Template(template_path)
    items = parse_resume_spec(spec_text) if kind == "resume" else parse_cover_spec(spec_text)
    if not items:
        raise SystemExit("The spec is empty: nothing to build.")
    tpl.clear_body()
    paras = [tpl.add(k, text) for k, text in items]
    if kind == "cover":
        # Only body paragraphs get the template's first-line indent: the greeting
        # and the short sign-off lines ("Best," and the name) start at the margin.
        edges = paras[:1]
        for p in reversed(paras[1:]):
            if len(p.text) > 60:
                break
            edges.append(p)
        for p in edges:
            _no_first_line_indent(p)
    tpl.save(out_path)


def _no_first_line_indent(para):
    ppr = para._p.find(qn("w:pPr"))
    ind = ppr.find(qn("w:ind")) if ppr is not None else None
    if ind is None:
        return
    for attr in ("w:firstLine", "w:firstLineChars", "w:hanging", "w:hangingChars"):
        ind.attrib.pop(qn(attr), None)
    if not ind.attrib:
        ppr.remove(ind)


def to_text(path):
    """Dump a .docx as spec-like text, so examples can be read and reused."""
    d = docx.Document(path)
    lines = []
    for sec in d.sections[:1]:
        for p in sec.header.paragraphs:
            if p.text.strip():
                lines.append(f"<!-- header: {p.text.strip()} -->")
    for p in d.paragraphs:
        kind = _classify(p) or "blank"
        text = "".join(f"**{r.text}**" if r.bold and r.text.strip() else r.text for r in p.runs)
        text = text.replace("****", "")
        if kind in ("entry", "bullet_tab"):
            text = re.sub(r"\s*\t\s*", " || ", text, count=1)
        prefix = {"section": "# ", "entry": "## ", "center": "### ", "bullet": "- ",
                  "bullet_tab": "- ", "skill": "+ ", "normal": "", "blank": ""}[kind]
        lines.append(prefix + text.strip() if kind != "blank" else "")
    return "\n".join(lines)
