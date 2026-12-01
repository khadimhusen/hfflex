"""Hindi / Marathi text in the minutes PDF (see pdf_shaping.py)."""
from io import BytesIO
from unittest import mock

from pypdf import PdfReader
from reportlab.lib.styles import ParagraphStyle

from meetings import pdf_shaping
from meetings.models import Meeting
from meetings.pdf_shaping import ShapedParagraph, contains_devanagari, devanagari_font, needs_shaping
from meetings.pdfs import build_minutes_pdf
from meetings.test_meetings import MEETINGS, MeetingBase

HINDI = 'हिन्दी'                       # हिन्दी
CYLINDER = 'सिलिंडर'                # सिलिंडर
MARATHI = 'मराठी'                           # मराठी
OUTSIDE = 'राहुल पाटील'   # राहुल पाटील
TASK = 'डिलीवरी भेजना'   # डिलीवरी भेजना


def pdf_text(pdf):
    return ' '.join(page.extract_text() or '' for page in PdfReader(BytesIO(pdf)).pages)


class ShapingTests(MeetingBase):
    def test_which_text_needs_shaping(self):
        self.assertTrue(contains_devanagari(f'Meeting {HINDI}'))
        self.assertTrue(needs_shaping(HINDI))
        for text in ('English only', '', None, 'Rs 5,000'):
            self.assertFalse(needs_shaping(text))

    def test_the_short_i_sign_is_moved_before_its_consonant(self):
        # typed as KA + short-i sign, but drawn short-i first: that reordering is what the PDF library alone cannot do
        font = devanagari_font()
        glyphs, advance = font.shape('कि')
        first_glyph = glyphs[0][0]
        self.assertEqual(first_glyph, font.font.get_nominal_glyph(0x093F))
        self.assertGreater(advance, 0)

    def test_a_conjunct_becomes_fewer_glyphs_than_letters(self):
        glyphs, _ = devanagari_font().shape('क्ष')          # KA + virama + SSA -> one glyph
        self.assertEqual(len(glyphs), 1)


class ParagraphLayoutTests(MeetingBase):
    style = ParagraphStyle('t', fontName='Helvetica', fontSize=10, leading=13)

    def test_long_mixed_text_wraps_onto_several_lines(self):
        words = f'{HINDI} English {MARATHI} words ' * 12
        paragraph = ShapedParagraph.from_text(words, self.style)
        _, height_wide = paragraph.wrap(500, 1000)
        lines_wide = len(paragraph._lines)
        _, height_narrow = paragraph.wrap(120, 1000)
        self.assertGreater(len(paragraph._lines), lines_wide)
        self.assertGreater(height_narrow, height_wide)

    def test_an_explicit_break_starts_a_new_line(self):
        paragraph = ShapedParagraph.from_text(f'{HINDI}\n{MARATHI}', self.style)
        paragraph.wrap(500, 1000)
        self.assertEqual(len(paragraph._lines), 2)

    def test_a_tall_paragraph_splits_between_lines(self):
        paragraph = ShapedParagraph.from_text(f'{HINDI} words ' * 200, self.style)
        _, total = paragraph.wrap(300, 10000)
        parts = paragraph.split(300, total / 2)
        self.assertEqual(len(parts), 2)
        self.assertEqual(len(parts[0]._lines) + len(parts[1]._lines), len(paragraph._lines))


class PdfWithHindiTests(MeetingBase):
    def meeting(self, **extra):
        created = self.create(**extra)
        return Meeting.objects.get(pk=created['id'])

    def test_every_text_field_can_hold_hindi_and_marathi(self):
        meeting = self.meeting(
            title=f'{HINDI} baithak', location=CYLINDER,
            agenda=f'<ol><li>{CYLINDER}</li></ol>',
            minutes=(f'<h3>{MARATHI}</h3><div>English <b>{HINDI}</b> <i>{MARATHI}</i> '
                     f'<font size="5">{CYLINDER}</font></div><ul><li>{HINDI} bullet</li></ul>'),
            attendees=[{'name': OUTSIDE, 'organisation': CYLINDER}],
            action_items=[{'description': TASK, 'owner': self.owner.pk, 'due_date': '2001-03-05'}])
        pdf = build_minutes_pdf(meeting)
        self.assertTrue(pdf.startswith(b'%PDF'))
        text = pdf_text(pdf)
        for word in (HINDI, CYLINDER, MARATHI, OUTSIDE, TASK):
            self.assertIn(word, text)

    def test_the_api_pdf_download_works_with_hindi(self):
        created = self.create(minutes=f'<div>{HINDI}</div>')
        response = self.api.get(f'{MEETINGS}{created["id"]}/pdf/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(HINDI, pdf_text(response.content))

    def test_english_only_minutes_are_unchanged(self):
        meeting = self.meeting(minutes='<div>Plain <b>English</b> minutes</div>')
        self.assertIn('Plain English minutes', pdf_text(build_minutes_pdf(meeting)).replace('\n', ' '))

    def test_a_very_long_hindi_paragraph_runs_over_pages(self):
        sentence = f'{HINDI} {MARATHI} {CYLINDER} English words that make the line long enough to wrap. '
        meeting = self.meeting(minutes=f'<div>{sentence * 400}</div>')
        pdf = build_minutes_pdf(meeting)
        self.assertGreater(len(PdfReader(BytesIO(pdf)).pages), 1)

    def test_without_the_shaping_library_the_pdf_still_builds(self):
        meeting = self.meeting(minutes=f'<div>{HINDI}</div>', title=HINDI)
        with mock.patch.object(pdf_shaping, 'hb', None):
            self.assertTrue(build_minutes_pdf(meeting).startswith(b'%PDF'))
