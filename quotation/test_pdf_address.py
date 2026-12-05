"""The customer block on the quotation PDFs: a long name or address wraps instead of running off the page."""
import io
from types import SimpleNamespace
from unittest import SkipTest

from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from quotation.models import Quotation
from quotation.pdfviews import H, HEADER_H, MARGIN_L, MARGIN_R, W, header_height, party_block, wrap_text

ADDRESS = ('H-12, AT VAVEGHAR, POST KHADAVALI, Kalyan Tahashil (Except Kalyan Dombivali Municipal Corporation), '
           'Kalyan Tahashil (Thane)')
RIGHT = W - MARGIN_R


def width(text):
    return stringWidth(text, 'arial', 9)


def quote(add=ADDRESS, partyname='Jijai Enterprise', contact='9527089064'):
    return SimpleNamespace(partyname=partyname, add=add, contact=contact)


def words(text):
    return ''.join(text.split())


class WrapTests(SimpleTestCase):
    def test_every_line_fits_and_nothing_is_lost(self):
        lines = wrap_text(ADDRESS, 300)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(width(line) <= 300 for line in lines), lines)
        self.assertEqual(words(''.join(lines)), words(ADDRESS))

    def test_a_short_address_is_left_alone(self):
        self.assertEqual(wrap_text('Gardi, Vita', 300), ['Gardi, Vita'])
        self.assertEqual(wrap_text('', 300), ['-'])
        self.assertEqual(wrap_text(None, 300), ['-'])

    def test_line_breaks_that_were_typed_are_kept(self):
        self.assertEqual(wrap_text('Plot 4\r\nMIDC\n\nVita', 300), ['Plot 4', 'MIDC', 'Vita'])

    def test_commas_without_spaces_and_one_endless_word_still_fit(self):
        for text in (ADDRESS.replace(', ', ','), 'X' * 400):
            lines = wrap_text(text, 200)
            self.assertTrue(all(width(line) <= 200 for line in lines), lines)
            self.assertEqual(words(''.join(lines)), words(text))


class LayoutTests(SimpleTestCase):
    def test_a_short_block_sits_exactly_where_it_did(self):
        rows, extra = party_block(quote(add='Gardi, Vita'), RIGHT)
        self.assertEqual([drop for drop, _, _ in rows], [0, 13, 26])
        self.assertEqual(extra, 0)
        self.assertEqual(header_height(extra), HEADER_H)

    def test_a_long_address_pushes_the_contact_line_down_and_stays_on_the_page(self):
        rows, extra = party_block(quote(), RIGHT)
        self.assertGreaterEqual(extra, 11)
        self.assertTrue(rows[-1][2].startswith('Contact  : '))
        self.assertEqual(rows[-1][0], 26 + extra)
        for _, indent, text in rows:
            self.assertLessEqual(MARGIN_L + indent + width(text), RIGHT + 0.01, text)
        continuation = [r for r in rows if r[1]]
        self.assertTrue(continuation and all(abs(r[1] - width('Address  : ')) < 0.01 for r in continuation))

    def test_a_very_long_block_moves_the_table_down(self):
        rows, extra = party_block(quote(add='line\n' * 8, partyname='ENTERPRISE ' * 12), RIGHT)
        self.assertGreater(header_height(extra), HEADER_H)
        self.assertGreater(header_height(extra), 152 + extra)          # the table starts under the divider


class QuotePdfTests(TestCase):
    """The three real PDFs, for an existing quotation given the long address."""

    def setUp(self):
        existing = Quotation.objects.exclude(approvedby=None).exclude(createdby=None).order_by('-id').first()
        if existing is None:
            raise SkipTest('no approved quotation to print')
        Quotation.objects.filter(pk=existing.pk).update(add=ADDRESS, partyname='JIJAI ENTERPRISE')
        self.pk = existing.pk
        self.client = Client()
        self.client.force_login(User.objects.create_superuser('pdfroot', 'p@example.com', 'x'))

    def pieces(self, name):
        response = self.client.get(f'/quotation/{name}/{self.pk}/')
        self.assertEqual(response.status_code, 200)
        page = PdfReader(io.BytesIO(b''.join(response.streaming_content))).pages[0]
        found = []

        def visit(text, cm, tm, font, size):
            if text.strip():
                found.append((tm[4], tm[5], text.strip()))
        page.extract_text(visitor_text=visit)
        return found

    def test_the_address_wraps_inside_the_page_on_all_three(self):
        for name in ('quotepdf', 'quotepdf-v2', 'letterheadquotepdf'):
            found = self.pieces(name)
            start = next(i for i, p in enumerate(found) if p[2].startswith('Address'))
            end = next(i for i, p in enumerate(found) if p[2].startswith('Contact  :'))
            block = found[start:end]
            self.assertGreaterEqual(len(block), 2, name)
            for x, _, text in block:
                self.assertLessEqual(x + width(text), RIGHT + 0.5, f'{name}: {text}')
            self.assertEqual(words(''.join(t for _, _, t in block)), words('Address  : ' + ADDRESS), name)
            contact_y = found[end][1]
            self.assertLess(contact_y, block[-1][1], name)
            heading = next(p for p in found if p[2] == 'Description')            # the item table comes after
            self.assertLess(heading[1], contact_y - 8, name)
            self.assertLess(contact_y, H)
