# Shared by the desk panels (not a panel itself: names starting with _ are
# skipped). A panel is one tmux pane of the desk (`cmatrix-saver desk`): it
# draws into its whole pane, fetches its data on its own interval in a
# thread (so a slow helm call never freezes the clock), and gets keys when
# the desk is focused and its pane is the active one.
#
# Subclass Panel and fill in:
#   fetch()     slow work (helm, D-Bus, git); returns the new self.data.
#               Runs every EVERY seconds, and at once after poke().
#   draw()      paint self.data with put()/text()/bar() into a cleared
#               buffer; called every TICK seconds and after each fetch
#   on_key(ch)  a key (arrows arrive as h/j/k/l)
#
# The screen buffer, colour handling and diffed output are _scene.Scene's.
import json, os, select, shutil, subprocess, sys, threading, time, tomllib
import unicodedata

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scenes"))
from _scene import Scene, main, mix  # noqa: E402,F401

BRIGHT, RED, DARK, DEEP = "#ff4444", "#cc2222", "#882222", "#551515"
WHITE, GREY, DIM, FAINT = "#e0e0e0", "#999999", "#666666", "#333333"
GREEN = "#44aa44"  # done, and only done
BLACK = "#000000"

RUN = os.environ.get("CMATRIX_SAVER_RUN") or "%s/cmatrix-saver-%d" % (
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), os.getuid())
CONF = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                    "cmatrix-saver", "desk.toml")
ARROWS = {"\033[A": "k", "\033[B": "j", "\033[C": "l", "\033[D": "h"}


def config(name):
    """This panel's table from desk.toml ([panels.NAME]), or {}."""
    try:
        with open(CONF, "rb") as f:
            return tomllib.load(f).get("panels", {}).get(name, {})
    except (OSError, ValueError):
        return {}


def width(t):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in t)


def fit(t, w):
    """t cut to w columns, with … if anything went."""
    t = "".join(c for c in str(t) if c.isprintable())
    if w <= 0:
        return ""
    if width(t) <= w:
        return t
    out = ""
    for c in t:
        if width(out + c) > w - 1:
            break
        out += c
    return out + "…"


def wrap(t, w, rows):
    """t word-wrapped to w columns, at most rows lines (the last one cut)."""
    words, lines, cur = str(t).split(), [], ""
    for word in words:
        if cur and width(cur + " " + word) > w:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        lines.append(cur)
    if len(lines) > rows:
        lines = lines[:rows]
        lines[-1] = fit(lines[-1] + " …", w) if width(lines[-1]) + 2 > w else lines[-1] + " …"
    return [fit(line, w) for line in lines]


def hm(secs, seconds=False):
    """Seconds as h:mm (or m:ss / h:mm:ss with seconds=True)."""
    secs = max(int(secs), 0)
    h, m, s = secs // 3600, secs // 60 % 60, secs % 60
    if seconds:
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    return f"{h}:{m:02d}"


def ago(ms):
    m = int((time.time() * 1000 - int(ms)) // 60000)
    return "now" if m < 1 else f"{m}m" if m < 60 else f"{m // 60}h{m % 60:02d}" if m < 1440 else f"{m // 1440}d"


HELM_FALLBACK = "http://alexandria/helm/api"


def helm_cmd():
    found = os.environ.get("CMATRIX_SAVER_HELM") or shutil.which("helm")
    return found or os.path.expanduser("~/vault/helm/cli/helm")


def helm(*args, parse=True):
    """Run the helm CLI (JSON out when parse); retries on the LAN URL."""
    last = None
    for url in (None, HELM_FALLBACK):
        env = dict(os.environ)
        if url:
            env["HELM_URL"] = url
        try:
            p = subprocess.run([helm_cmd(), *args], capture_output=True, text=True,
                               timeout=20, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            last = str(e)
            continue
        if p.returncode == 0:
            return json.loads(p.stdout) if parse else p.stdout
        last = (p.stderr.strip().splitlines() or ["helm failed"])[-1]
    raise RuntimeError(f"helm: {last}")


def desk(action):
    """`cmatrix-saver desk focus|unfocus`, without waiting on it."""
    exe = shutil.which("cmatrix-saver") or os.path.expanduser("~/.local/bin/cmatrix-saver")
    subprocess.Popen([exe, "desk", action], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


# Big digits for the clock and the countdown: 3x5 pixels, drawn two columns
# to a pixel so they come out roughly square.
FONT = {
    "0": ["###", "#.#", "#.#", "#.#", "###"], "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["###", "..#", "###", "#..", "###"], "3": ["###", "..#", ".##", "..#", "###"],
    "4": ["#.#", "#.#", "###", "..#", "..#"], "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"], "7": ["###", "..#", ".#.", ".#.", ".#."],
    "8": ["###", "#.#", "###", "#.#", "###"], "9": ["###", "#.#", "###", "..#", "###"],
    ":": [".", "#", ".", "#", "."], "-": ["...", "...", "###", "...", "..."],
    " ": ["...", "...", "...", "...", "..."],
}
GLYPHS = "01#$%&@*+=<>/\\|[]{}?!~^"


def big_size(s, scale):
    cols = sum(len(FONT[c][0]) * 2 * scale + 2 * scale for c in s) - 2 * scale
    return cols, 5 * scale


def big_scale(s, w, h):
    """The largest scale at which s fits in w x h (at least 1)."""
    scale = 1
    while big_size(s, scale + 1)[0] <= w and big_size(s, scale + 1)[1] <= h:
        scale += 1
    return scale


# Smooth digits: s drawn from a real font (FACE, or a panel's `font` in
# desk.toml) with cairo, two pixels to a cell in half blocks, each shaded
# by how much of it the glyph covers, so the edges come out antialiased.
FACE = "BlexMono Nerd Font Mono SemiBold"
_shapes = {}


def smooth_shape(s, cols, rows, face=None):
    """(columns, rows, coverage rows 0-15, x where each character starts)
    for s fitted into cols x rows cells; None without cairo / pango or room."""
    key = (s, cols, rows, face)
    if key in _shapes:
        return _shapes[key]
    if cols < 4 or rows < 3:
        return None
    try:
        import cairo, gi
        gi.require_version("Pango", "1.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import Pango, PangoCairo
    except (ImportError, ValueError):
        return None
    pw, ph = cols, rows * 2

    def layout(cr, text, size):
        lay = PangoCairo.create_layout(cr)
        # unhinted, unrounded: the size scales smoothly and measures true
        ctx = lay.get_context()
        fo = cairo.FontOptions()
        fo.set_hint_metrics(cairo.HINT_METRICS_OFF)
        fo.set_hint_style(cairo.HINT_STYLE_NONE)
        PangoCairo.context_set_font_options(ctx, fo)
        ctx.set_round_glyph_positions(False)
        lay.context_changed()
        desc = Pango.FontDescription.from_string(face or FACE)
        desc.set_absolute_size(size * Pango.SCALE)
        lay.set_font_description(desc)
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_font_features_new("tnum"))  # digits all one width
        lay.set_attributes(attrs)
        lay.set_text(text, -1)
        return lay

    # sized and placed by the same string with 8 for every digit, so the
    # digits don't wobble as they change
    ref = "".join("8" if c.isdigit() else c for c in s)
    probe = cairo.Context(cairo.ImageSurface(cairo.FORMAT_A8, 1, 1))
    ink = layout(probe, ref, 100).get_pixel_extents()[0]
    if ink.width <= 0 or ink.height <= 0:
        return None
    size = 100 * min(pw / ink.width, ph / ink.height)
    ink = layout(probe, ref, size).get_pixel_extents()[0]
    while (ink.width > pw or ink.height > ph) and size > 4:
        size *= 0.96
        ink = layout(probe, ref, size).get_pixel_extents()[0]
    cw, chp = min(ink.width + 1, pw), min(ink.height + 1, ph)
    ch = (chp + 1) // 2
    surf = cairo.ImageSurface(cairo.FORMAT_A8, cw, ch * 2)
    cr = cairo.Context(surf)
    lay = layout(cr, s, size)
    dy = (ch * 2 - ink.height) / 2
    cr.move_to(-ink.x, -ink.y + dy)
    PangoCairo.show_layout(cr, lay)
    surf.flush()
    data, stride = surf.get_data(), surf.get_stride()
    cov = [[round(data[y * stride + x] * 15 / 255) for x in range(cw)] for y in range(ch * 2)]
    starts = [max(lay.index_to_pos(len(s[:i].encode())).x // Pango.SCALE - ink.x, 0) for i in range(len(s))]
    if len(_shapes) > 64:
        _shapes.clear()
    _shapes[key] = shape = (cw, ch, cov, starts)
    return shape


class Panel(Scene):
    EVERY = 60  # seconds between fetches
    TICK = 1.0  # seconds between draws

    def __init__(self):
        super().__init__()
        self.data = None
        self.error = None
        self.fetching = False
        self.fetched_at = 0.0
        self._due = 0.0
        self._wake_r, self._wake_w = os.pipe()
        self._painted = 0.0
        # the smooth digits' font: this panel's `font` in desk.toml, else FACE
        self.face = config(os.path.basename(sys.argv[0])).get("font")

    # -- for panels ---------------------------------------------------------

    def fetch(self):
        return None

    def draw(self):
        pass

    def on_key(self, ch):
        pass

    def poke(self):
        """Fetch again now rather than at the next interval."""
        self._due = 0.0
        self.wake()

    def wake(self):
        os.write(self._wake_w, b"x")

    def later(self, fn, *args):
        """fn(*args) in a thread (a D-Bus call or helm tick), then fetch."""
        def go():
            try:
                fn(*args)
            except Exception as e:
                self.error = str(e)
            self.poke()
        threading.Thread(target=go, daemon=True).start()

    def text(self, x, y, s, fg=None, bg=None):
        """Like Scene.text, wide characters taking two cells."""
        for ch in str(s):
            self.put(x, y, ch, fg, bg)
            x += 1
            if unicodedata.east_asian_width(ch) in "WF":
                self.put(x, y, "", fg, bg)
                x += 1
        return x

    def bar(self, x, y, w, frac, fg=RED, bg=FAINT, ch="━"):
        """A w-cell bar, frac of it lit."""
        lit = round(max(0.0, min(1.0, frac)) * w)
        for i in range(w):
            self.put(x + i, y, ch, fg if i < lit else bg)

    def big(self, x, y, s, scale, fg=RED, scramble=None):
        """s in FONT at (x, y). scramble: per character, show a random glyph
        (dim) instead of the block for cells not yet resolved (decrypt)."""
        import random
        for i, c in enumerate(s):
            rows = FONT.get(c, FONT[" "])
            for py, row in enumerate(rows):
                for px, on in enumerate(row):
                    if on != "#":
                        continue
                    for dy in range(scale):
                        for dx in range(2 * scale):
                            cx, cy = x + px * 2 * scale + dx, y + py * scale + dy
                            if scramble and scramble[i]:
                                self.put(cx, cy, random.choice(GLYPHS), DIM)
                            else:
                                self.put(cx, cy, "█", fg)
            x += len(rows[0]) * 2 * scale + 2 * scale

    def half(self, x, y, s, fg=RED):
        """s in FONT at half height: two pixel rows to a text row, in
        half blocks (3 rows tall)."""
        for c in s:
            rows = FONT.get(c, FONT[" "])
            for ty in range(3):
                top = rows[2 * ty]
                bot = rows[2 * ty + 1] if 2 * ty + 1 < 5 else "." * len(top)
                for px in range(len(top)):
                    ch = {(1, 1): "█", (1, 0): "▀", (0, 1): "▄"}.get((top[px] == "#", bot[px] == "#"))
                    if ch:
                        self.put(x + px * 2, y + ty, ch, fg)
                        self.put(x + px * 2 + 1, y + ty, ch, fg)
            x += len(rows[0]) * 2 + 2

    def smooth(self, x, y, s, cols, rows, fg=RED, scramble=None):
        """s from FACE at (x, y), as big as fits cols x rows; returns its
        (columns, rows) on screen."""
        shape = smooth_shape(s, cols, rows, self.face)
        if not shape:
            return None
        cw, ch, cov, starts = shape
        import random
        for ty in range(ch):
            top, bot = cov[2 * ty], cov[2 * ty + 1]
            for tx in range(cw):
                a, b = top[tx], bot[tx]
                if not a and not b:
                    continue
                if scramble:
                    i = max(j for j, at in enumerate(starts) if at <= tx)
                    if i < len(scramble) and scramble[i]:
                        if a + b > 8:
                            self.put(x + tx, y + ty, random.choice(GLYPHS), DIM)
                        continue
                self.put(x + tx, y + ty, "▀", mix(BLACK, fg, a / 15), mix(BLACK, fg, b / 15))
        return cw, ch

    def digits(self, s, room, fg=RED, scramble=None, below=0):
        """s as big as fits in rows 0..room-1 with `below` rows left under
        it (a label), digits and label centred together: smooth FACE
        digits, else FONT blocks, else half blocks, else plain text.
        Returns the first row under the digits."""
        shape = smooth_shape(s, self.w - 4, room - below, self.face) if room - below >= 3 else None
        if shape:
            cw, ch = shape[0], shape[1]
            top = max((room - ch - below) // 2, 0)
            self.smooth((self.w - cw) // 2, top, s, self.w - 4, room - below, fg, scramble)
            self.digit_box = ((self.w - cw) // 2, cw)
            return top + ch
        scale = big_scale(s, self.w - 2, room - below)
        bw, bh = big_size(s, scale)
        self.digit_box = ((self.w - bw) // 2, bw)
        if bw <= self.w - 2 and bh + below <= room:
            top = max((room - bh - below) // 2, 0)
            self.big((self.w - bw) // 2, top, s, scale, fg, scramble)
            return top + bh
        half_w = big_size(s, 1)[0]
        if half_w <= self.w - 2 and 3 + below <= room:
            top = max((room - 3 - below) // 2, 0)
            self.half((self.w - half_w) // 2, top, s, fg)
            self.digit_box = ((self.w - half_w) // 2, half_w)
            return top + 3
        top = max((room - 1 - below) // 2, 0)
        self.centre(top, s, fg)
        self.digit_box = ((self.w - len(s)) // 2, len(s))
        return top + 1

    def para(self, x, y, s, w, fg=None, bg=None, rows=3, bottom=None):
        """s word-wrapped to w columns from (x, y): at most rows lines, none
        at or below row bottom (the panel's foot by default). Returns the
        row after it."""
        bottom = self.h if bottom is None else bottom
        for line in wrap(s, w, max(min(rows, bottom - y), 1)) if w > 0 else []:
            if y >= bottom:
                break
            self.text(x, y, line, fg, bg)
            y += 1
        return y

    def centre(self, y, s, fg=None, bg=None):
        self.text(max((self.w - width(s)) // 2, 0), y, fit(s, self.w), fg, bg)

    def message(self, s, fg=DIM):
        """One line, centred, for a panel with nothing (or no way) to show."""
        self.centre(self.h // 2, s, fg)

    def hints(self, s):
        """Key hints along the bottom row, dim."""
        self.text(1, self.h - 1, fit(s, self.w - 2), FAINT)

    # -- the loop ----------------------------------------------------------

    def key(self, ch):
        self.on_key(ch)

    def _fetch(self):
        try:
            self.data = self.fetch()
            self.error = None
            self.fetched_at = time.time()
        except Exception as e:
            self.error = str(e) or type(e).__name__
        finally:
            self.fetching = False
            self.wake()

    def run(self):
        while True:
            # the size, checked every tick as well as on SIGWINCH: one that
            # lands mid-startup is easy to lose, and a panel is cheap to measure
            cols, rows = os.get_terminal_size()
            if self.resized or (max(cols, 8), max(rows, 4)) != (self.w, self.h):
                self.resized = False
                self.measure()
            now = time.monotonic()
            # every so often everything goes out again, so a frame torn by
            # a resize mid-write can't leave stray cells behind for good
            if now - self._painted > 15:
                self._painted = now
                self.repaint()
            if not self.fetching and now >= self._due:
                self.fetching = True
                self._due = now + self.EVERY
                threading.Thread(target=self._fetch, daemon=True).start()
            self.clear()
            try:
                self.draw()
            except Exception as e:  # a panel bug shows, rather than killing the pane
                self.clear()
                self.message(fit(f"draw: {e}", self.w - 2), RED)
            self.flush()
            # wake on the TICK boundary so clocks change on the second
            wait = self.TICK - (time.time() % self.TICK) if self.TICK >= 1 else self.TICK
            r, _, _ = select.select([sys.stdin, self._wake_r], [], [], wait)
            if self._wake_r in r:
                os.read(self._wake_r, 64)
            if sys.stdin in r:
                got = os.read(sys.stdin.fileno(), 64)
                if not got:
                    time.sleep(wait)
                    continue
                s = got.decode(errors="ignore")
                for seq, k in ARROWS.items():
                    s = s.replace(seq, k)
                for ch in s:
                    if ch != "\033":
                        self.key(ch)
