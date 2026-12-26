"""Revised CVs stay clean: whole names, no stray marks. Run: python tests/test_revised_cv.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pymupdf

import cv_processor as c


def redact(lines, name="Asha Verma"):
    doc = pymupdf.open()
    page = doc.new_page()
    for x, y, size, text in lines:
        page.insert_text((x, y), text, fontsize=size)
    c.redact_contacts(doc, name)
    return " / ".join(s.strip() for s in doc[0].get_text().splitlines() if s.strip())


def test_name_close_above_the_contact_row_stays_whole():
    for gap in (10, 12, 14, 18, 24):
        left = redact([(200, 60, 20, "ASHA VERMA"), (90, 60 + gap, 9, "+91 98250 12345 | asha.v@example.com | linkedin.com/in/asha-v")])
        assert left == "ASHA VERMA", (gap, left)


def test_no_brackets_labels_or_marks_left():
    for line, kept in (
        ("(+91) 98250 12345 | (asha@example.com) | Surat", "Surat"),
        ("+91 98250 12345 (M) | +91 98250 54321 (R)", ""),
        ("M: +91 98250 12345 E: asha@example.com", ""),
        ("Surat (Gujarat) | 98250 12345 & 98250 54321", "Surat (Gujarat)"),
        ("LinkedIn (linkedin.com/in/asha-v) | Surat", "Surat"),
        ("Email: [asha@example.com] Phone: <+91 98250 12345>", ""),
    ):
        assert redact([(40, 60, 9, line)]) == kept, line


def test_ordinary_text_is_untouched():
    for line in ("Tools: Excel (Advanced), Tally & SAP; B.Com (Hons.) - 2019", "1) Calls  2) Deals (B2B)", "Foo Pvt. Ltd. (Surat), Gujarat"):
        assert redact([(40, 500, 9, line), (40, 520, 9, "98250 12345")]) == line, line


def test_unreadable_small_capitals_are_letters_not_icons():
    def word(text, x, font="OpenSans"):
        return [(ch, font, pymupdf.Rect(x + i * 8, 40, x + i * 8 + 8, 56)) for i, ch in enumerate(text)]

    chars = word("V\uf765\uf772\uf76d\uf761", 100) + word("\uf0e0", 300)
    runs = c._touching_runs(chars)
    assert c._unreadable_letters(chars, runs, []) == {1, 2, 3, 4}


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
