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


def test_a_link_or_email_on_two_lines_goes_whole():
    for lines, kept in (
        (("https://www.linkedin.com/in/asha-ver", "ma-1a2b3c4d5"), ""),
        (("linkedin.com/in/", "asha-verma"), ""),
        (("linkedin.com/in/asha-", "Verma-1a2b3c4d5"), ""),
        (("linkedin.com/in/ashaver", "ma"), ""),
        (("https://www.linkedin", ".com/in/asha-verma"), ""),
        (("https://www.linkedin.com/in/a", "sha-kumari-devi-", "verma-1a2b3c4d5"), ""),
        (("LinkedIn: linkedin.com/in/asha-ver", "ma-1a2b3c4d5"), ""),
        (("linkedin.com/in/asha-verma-1a2b", "3c4d5"), ""),
        (("https://sites.example.com/portfolio/asha", "verma/work_2024"), ""),
        (("asha.verma1990@gma", "il.com"), ""),
        (("asha.verma1990", "@example.com"), ""),
        (("asha.ver", "ma1990@example.com"), ""),
        (("asha.verma@example.co", "m"), ""),
        # What only sits under a link or an email stays.
        (("linkedin.com/in/asha-verma", "Surat, Gujarat"), "Surat, Gujarat"),
        (("linkedin.com/in/asha-verma", "surat"), "surat"),
        (("linkedin.com/in/asha-verma/", "Surat"), "Surat"),
        (("linkedin.com/in/asha-verma", "EDUCATION"), "EDUCATION"),
        (("linkedin.com/in/asha-verma", "Date of Birth: 12 May 1990"), "Date of Birth: 12 May 1990"),
        (("https://github.com/asha/shop", "e-commerce site for a retail client"), "e-commerce site for a retail client"),
        (("https://shop.example.com", "e-commerce"), "e-commerce"),
        (("https://github.com/asha/shop", "python"), "python"),
        (("https://github.com/asha/shop", "html/css", "Online shop for a large retail client in Surat"), "html/css / Online shop for a large retail client in Surat"),
        (("linkedin.com/in/asha-verma-1a2b3c4d5", "tally"), "tally"),
        (("linkedin.com/in/asha-verma", "2019"), "2019"),
        (("asha@example.com", "Gujarat"), "Gujarat"),
        (("Languages", "asha@example.com"), "Languages"),
    ):
        left = redact([(70, 200 + i * 12, 9, line) for i, line in enumerate(lines)])
        assert left == kept, (lines, left)


def test_the_letters_in_beside_a_linkedin_link_go():
    link = [(70, 200, 9, "https://www.linkedin.com/in/asha-ver"), (70, 212, 9, "ma-1a2b3c4d5")]
    assert redact([(50, 202, 12, "in")] + link) == ""
    assert redact([(50, 200, 9, "in linkedin.com/in/asha-v")]) == ""
    # Any other "in" is a word.
    assert redact([(50, 240, 9, "in")] + link) == "in"
    assert redact([(50, 200, 9, "Trained in Surat")]) == "Trained in Surat"


def test_ordinary_text_is_untouched():
    for line in ("Tools: Excel (Advanced), Tally & SAP; B.Com (Hons.) - 2019", "1) Calls  2) Deals (B2B)", "Foo Pvt. Ltd. (Surat), Gujarat"):
        assert redact([(40, 500, 9, line), (40, 520, 9, "98250 12345")]) == line, line


def test_unreadable_small_capitals_are_letters_not_icons():
    def word(text, x, font="OpenSans"):
        return [(ch, font, pymupdf.Rect(x + i * 8, 40, x + i * 8 + 8, 56)) for i, ch in enumerate(text)]

    chars = word("V\uf765\uf772\uf76d\uf761", 100) + word("\uf0e0", 300)
    runs = c._touching_runs(chars)
    assert c._unreadable_letters(chars, runs, []) == {1, 2, 3, 4}


def test_details_inside_a_picture_are_erased_and_the_name_stays():
    draft = pymupdf.open()
    page = draft.new_page(width=500, height=120)
    for x, y, size, text in (
        (20, 30, 18, "ASHA VERMA"), (330, 30, 12, "CIVIL ENGINEER"),
        (20, 60, 12, "E-mail: - asha.verma@example.com"), (330, 60, 12, "+91 98250 12345"),
    ):
        page.insert_text((x, y), text, fontsize=size)
    doc = pymupdf.open()
    sheet = doc.new_page()
    sheet.insert_image(pymupdf.Rect(50, 60, 550, 180), pixmap=page.get_pixmap(dpi=200))
    sheet.insert_text((60, 300), "Worked on residential projects.", fontsize=10)
    report = c.redact_contacts(doc, "Asha Verma")
    assert report.pages_read_from_pictures == [1]
    shown = " ".join(t for p in c._read_pictures(doc[0]) for t, _s in p.lines)
    assert "ASHA VERMA" in shown and "CIVIL ENGINEER" in shown, shown
    assert "@" not in shown and "98250" not in shown and "mail" not in shown.lower(), shown


def test_home_address_goes_and_the_city_stays():
    for lines, kept in (
        (("12, Kaveri Nagar-3", "Station road, Lakhanpura,", "B/H.Meghdoot Soc.,", "Surat-395999"), "Lakhanpura, / Surat"),
        (("C/14 MEGHDOOT SOCI,OPP MEHTA", "SPORTS GROUND LAKHAN,", "BHARUCH,", "GUJARAT-392999."), "BHARUCH, / GUJARAT"),
        (("Shree Kunj, Lakhanpura, Surat - 395999",), "Lakhanpura, Surat"),
        (("Shree Kunj, Lakhanpura, Surat - 395999 | +91 98250 12345",), "Lakhanpura, Surat"),
        (("CURRICULUM VITAE  C-14, MEGHDOOT SOCIETY,",), "CURRICULUM VITAE"),
        (("Koregaon Park, Pune - 411001",), "Koregaon Park, Pune"),
    ):
        left = redact([(40, 80 + i * 13, 10, line) for i, line in enumerate(lines)])
        assert left == kept, (lines, left)


def test_current_location_starts_with_capitals():
    for typed, shown in (
        ("surat", "Surat"), ("  navi  mumbai ", "Navi Mumbai"), ("SURAT", "Surat"), ("sURAT", "Surat"),
        ("NAVI MUMBAI, MAHARASHTRA", "Navi Mumbai, Maharashtra"), ("DELHI NCR", "Delhi NCR"), ("SURAT OR VAPI", "Surat or Vapi"),
        ("surat, gujarat", "Surat, Gujarat"), ("delhi NCR", "Delhi NCR"),
        ("surat/vapi (open to pune)", "Surat/Vapi (Open to Pune)"), ("2nd floor, adajan", "2nd Floor, Adajan"),
    ):
        details = c.CvDetails.from_dict({
            "candidate_name": "asha verma", "job_title": "Analyst", "current_location": typed,
            "current_salary": "6", "notice_period": "30", "recruiter_note": "note",
        })
        assert details.current_location == shown, (typed, details.current_location)


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
