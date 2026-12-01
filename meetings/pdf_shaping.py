"""Hindi and Marathi (Devanagari) text in the minutes PDF.

The PDF library draws characters one after another in the order they were typed,
and its built-in Helvetica has no Devanagari letters at all. Devanagari needs
*shaping*: the short "i" vowel sign is drawn before its consonant, letters join
into conjuncts, marks sit above or below. So for any paragraph that contains
Devanagari we shape those words with HarfBuzz (the `uharfbuzz` package) using the
Lohit Devanagari font (bundled in meetings/fonts), and draw the resulting glyph
outlines ourselves. English words in the same paragraph stay Helvetica.

An invisible copy of the text is laid under the outlines, so the PDF can still be
searched and copied from.

If `uharfbuzz` or the font is missing, `needs_shaping` says no and the normal
paragraph is used (Devanagari then shows as empty boxes, but nothing breaks)."""
import copy
import os
import re

from django.conf import settings
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import FILL_NON_ZERO
from reportlab.platypus import Flowable

try:
    import uharfbuzz as hb
except ImportError:                                  # the PDF still builds, only without Devanagari
    hb = None

# Lohit Devanagari (SIL Open Font License). A copy lives inside this app, because the project's
# static/ folder is not in git and so would be missing on a freshly set-up server.
_BUNDLED_FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts', 'Lohit-Devanagari.ttf')
_STATIC_FONT = os.path.join(settings.BASE_DIR, 'static', 'fonts', 'Lohit-Devanagari.ttf')
FONT_FILE = _BUNDLED_FONT if os.path.exists(_BUNDLED_FONT) else _STATIC_FONT
SEARCH_FONT = 'MeetingDevanagari'       # the same font, registered for the invisible searchable copy
DEVA_SCALE = 1.1                        # Devanagari looks smaller than Latin at the same point size
LINK_COLOR = colors.HexColor('#1a56a8')

DEVANAGARI_RUN = re.compile('[ऀ-ॿ꣠-ꣿ‌‍]+')
HAS_DEVANAGARI = re.compile('[ऀ-ॿ꣠-ꣿ]')
LATIN_FACES = {(False, False): 'Helvetica', (True, False): 'Helvetica-Bold',
               (False, True): 'Helvetica-Oblique', (True, True): 'Helvetica-BoldOblique'}


def contains_devanagari(text):
    return bool(HAS_DEVANAGARI.search(text or ''))


def needs_shaping(text):
    """True when `text` has Devanagari and we are able to draw it properly."""
    return contains_devanagari(text) and hb is not None and os.path.exists(FONT_FILE)


# ---- the font: shaping and outlines ---------------------------------------------------

class _OutlinePen:
    """Collects a glyph's outline as moveto / lineto / cubic-curve commands."""

    def __init__(self):
        self.commands = []
        self.current = (0.0, 0.0)

    def moveTo(self, point):
        self.commands.append(('M', point))
        self.current = point

    def lineTo(self, point):
        self.commands.append(('L', point))
        self.current = point

    def curveTo(self, c1, c2, end):
        self.commands.append(('C', (c1, c2, end)))
        self.current = end

    def qCurveTo(self, *points):
        # Quadratic curves (TrueType); several control points imply on-curve points halfway between.
        controls, end = points[:-1], points[-1]
        for i, control in enumerate(controls):
            target = end if i == len(controls) - 1 else (
                (control[0] + controls[i + 1][0]) / 2, (control[1] + controls[i + 1][1]) / 2)
            p0 = self.current
            self.curveTo(
                (p0[0] + 2 / 3 * (control[0] - p0[0]), p0[1] + 2 / 3 * (control[1] - p0[1])),
                (target[0] + 2 / 3 * (control[0] - target[0]), target[1] + 2 / 3 * (control[1] - target[1])),
                target)

    def closePath(self):
        self.commands.append(('Z', None))

    endPath = closePath


class _DevanagariFont:
    def __init__(self):
        with open(FONT_FILE, 'rb') as handle:
            self.face = hb.Face(handle.read())
        self.font = hb.Font(self.face)
        self.upem = self.face.upem
        self._shaped = {}
        self._outlines = {}
        if SEARCH_FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(SEARCH_FONT, FONT_FILE))

    def shape(self, text):
        """-> ([(glyph id, x, y)], total advance), in font units."""
        if text not in self._shaped:
            buf = hb.Buffer()
            buf.add_str(text)
            buf.direction = 'ltr'
            buf.script = 'Deva'
            buf.language = 'hi'
            hb.shape(self.font, buf)
            glyphs, x = [], 0
            for info, position in zip(buf.glyph_infos, buf.glyph_positions):
                glyphs.append((info.codepoint, x + position.x_offset, position.y_offset))
                x += position.x_advance
            self._shaped[text] = (glyphs, x)
        return self._shaped[text]

    def outline(self, glyph_id):
        if glyph_id not in self._outlines:
            pen = _OutlinePen()
            self.font.draw_glyph_with_pen(glyph_id, pen)
            self._outlines[glyph_id] = pen.commands
        return self._outlines[glyph_id]


_font = None


def devanagari_font():
    global _font
    if _font is None:
        _font = _DevanagariFont()
    return _font


# ---- the paragraph ----------------------------------------------------------------------

class _Piece:
    """A stretch of text in one script and one style, with its measured width."""
    __slots__ = ('text', 'deva', 'bold', 'italic', 'underline', 'strike', 'size', 'href', 'width', 'glyphs')


class ShapedParagraph(Flowable):
    """A paragraph that can hold Devanagari. `runs` is [(text, flags)]: flags may have
    bold, italic, underline, strike, size (points), href; the text '\\n' is a line break.
    `style` is a ParagraphStyle (font size, leading, indents, colour, spacing)."""

    def __init__(self, runs, style, bulletText=None):
        super().__init__()
        self.runs = runs
        self.style = style
        self.bulletText = bulletText
        self._lines = []
        self._fixed = False                      # True for the halves made by split()
        self.hAlign = 'LEFT'

    @classmethod
    def from_text(cls, text, style, label=None):
        """Plain text (line breaks kept), optionally after a bold `label`."""
        runs = [(label, {'bold': True})] if label else []
        for number, line in enumerate((text or '').splitlines() or ['']):
            if number:
                runs.append(('\n', {}))
            runs.append((line, {}))
        return cls(runs, style)

    # -- measuring and line breaking ----

    def _pieces(self, text, flags):
        base_bold = 'Bold' in self.style.fontName
        size = flags.get('size') or self.style.fontSize
        bold = flags.get('bold') or base_bold
        italic = bool(flags.get('italic'))
        position = 0
        spans = [(m.start(), m.end()) for m in DEVANAGARI_RUN.finditer(text)]
        for start, end in spans + [(len(text), len(text))]:
            for chunk, deva in ((text[position:start], False), (text[start:end], True)):
                if not chunk:
                    continue
                piece = _Piece()
                piece.text, piece.deva = chunk, deva
                piece.bold, piece.italic = bold, italic
                piece.underline = bool(flags.get('underline') or flags.get('href'))
                piece.strike = bool(flags.get('strike'))
                piece.href = flags.get('href')
                piece.size = size * DEVA_SCALE if deva else size
                if deva:
                    piece.glyphs, advance = devanagari_font().shape(chunk)
                    piece.width = advance * piece.size / devanagari_font().upem
                else:
                    piece.glyphs = None
                    piece.width = stringWidth(chunk, LATIN_FACES[(bold, italic)], size)
                yield piece
            position = end

    def _words(self):
        """The text as words (lists of pieces) with the spaces and forced breaks between them."""
        word = []
        for text, flags in self.runs:
            if text == '\n':
                if word:
                    yield 'word', word
                    word = []
                yield 'br', None
                continue
            for part in re.split(r'(\s+)', text):
                if not part:
                    continue
                if part.isspace():
                    if word:
                        yield 'word', word
                        word = []
                    size = flags.get('size') or self.style.fontSize
                    bold = flags.get('bold') or 'Bold' in self.style.fontName
                    yield 'space', stringWidth(' ', LATIN_FACES[(bool(bold), False)], size)
                else:
                    word.extend(self._pieces(part, flags))
        if word:
            yield 'word', word

    def _layout(self, width):
        style = self.style
        lines = []
        items, x, pending_space, tallest = [], 0.0, 0.0, style.fontSize

        def finish():
            nonlocal items, x, pending_space, tallest
            height = max(style.leading, tallest * 1.3)
            baseline = (height - tallest) / 2 + tallest * 0.82        # distance down from the line's top
            lines.append((height, baseline, items))
            items, x, pending_space, tallest = [], 0.0, 0.0, style.fontSize

        for kind, value in self._words():
            if kind == 'br':
                finish()
            elif kind == 'space':
                pending_space = value if items else 0.0
            else:
                word_width = sum(piece.width for piece in value)
                if items and x + pending_space + word_width > width:
                    finish()
                x += pending_space
                pending_space = 0.0
                for piece in value:
                    items.append((x, piece))
                    x += piece.width
                    tallest = max(tallest, piece.size)
        if items or not lines:
            finish()
        # a leading or trailing empty line (a stray <br>) takes no room
        while len(lines) > 1 and not lines[0][2]:
            lines.pop(0)
        while len(lines) > 1 and not lines[-1][2]:
            lines.pop()
        return lines

    # -- the platypus protocol ----

    def wrap(self, availWidth, availHeight):
        if not self._fixed:
            inner = availWidth - self.style.leftIndent - getattr(self.style, 'rightIndent', 0)
            self._lines = self._layout(max(inner, 20))
        self.width = availWidth
        self.height = sum(height for height, _, _ in self._lines)
        return self.width, self.height

    def split(self, availWidth, availHeight):
        self.wrap(availWidth, availHeight)
        used, fits = 0, 0
        for height, _, _ in self._lines:
            if used + height > availHeight:
                break
            used += height
            fits += 1
        if fits == 0 or fits == len(self._lines):
            return []
        first, rest = copy.copy(self), copy.copy(self)
        first._lines, rest._lines = self._lines[:fits], self._lines[fits:]
        first._fixed = rest._fixed = True
        rest.bulletText = None
        for part in (first, rest):
            part.__dict__.pop('_postponed', None)      # platypus's "already moved to a new page" mark must not carry over
        return [first, rest]

    def draw(self):
        canvas, style = self.canv, self.style
        color = style.textColor or colors.black
        top = self.height
        for number, (height, baseline, items) in enumerate(self._lines):
            y = top - baseline
            if number == 0 and self.bulletText:
                canvas.setFillColor(color)
                canvas.setFont('Helvetica', style.fontSize)
                canvas.drawString(getattr(style, 'bulletIndent', 0), y, self.bulletText)
            for x, piece in items:
                self._draw_piece(canvas, style.leftIndent + x, y, piece, color)
            top -= height

    def _draw_piece(self, canvas, x, y, piece, color):
        fill = LINK_COLOR if piece.href else color
        canvas.setFillColor(fill)
        if piece.deva:
            self._draw_devanagari(canvas, x, y, piece, fill)
        else:
            canvas.setFont(LATIN_FACES[(piece.bold, piece.italic)], piece.size)
            canvas.drawString(x, y, piece.text)
        canvas.setStrokeColor(fill)
        canvas.setLineWidth(max(0.4, piece.size * 0.05))
        if piece.underline:
            canvas.line(x, y - piece.size * 0.15, x + piece.width, y - piece.size * 0.15)
        if piece.strike:
            canvas.line(x, y + piece.size * 0.3, x + piece.width, y + piece.size * 0.3)
        if piece.href:
            canvas.linkURL(piece.href, (x, y - piece.size * 0.2, x + piece.width, y + piece.size), relative=1)

    def _draw_devanagari(self, canvas, x, y, piece, fill):
        font = devanagari_font()
        scale = piece.size / font.upem
        shear = 0.2 if piece.italic else 0.0
        path = canvas.beginPath()

        def at(point, gx, gy):
            py = y + (gy + point[1]) * scale
            return x + (gx + point[0]) * scale + shear * (py - y), py

        for glyph_id, gx, gy in piece.glyphs:
            for command, data in font.outline(glyph_id):
                if command == 'M':
                    path.moveTo(*at(data, gx, gy))
                elif command == 'L':
                    path.lineTo(*at(data, gx, gy))
                elif command == 'C':
                    path.curveTo(*at(data[0], gx, gy), *at(data[1], gx, gy), *at(data[2], gx, gy))
                else:
                    path.close()
        canvas.saveState()
        canvas.setFillColor(fill)
        canvas.setStrokeColor(fill)
        canvas.setLineWidth(piece.size * 0.035)                 # a little weight stands in for bold
        canvas.drawPath(path, stroke=1 if piece.bold else 0, fill=1, fillMode=FILL_NON_ZERO)
        # Invisible text over the same place, so the words can be found and copied.
        hidden = canvas.beginText()
        hidden.setTextOrigin(x, y)
        hidden.setFont(SEARCH_FONT, piece.size)
        hidden.setTextRenderMode(3)
        hidden.textOut(piece.text)
        canvas.drawText(hidden)
        canvas.restoreState()
