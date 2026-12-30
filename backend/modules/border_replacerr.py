# modules/border_replacerr.py

import filecmp
import hashlib
import logging
import os
import re
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
    Union,
)

from PIL import Image, ImageDraw, ImageOps

from backend.util.base_module import ChubModule
from backend.util.border_rules import PlexRules, load_plex_rules
from backend.util.config import MUSIC_SOURCES, BorderReplacerrConfig, BorderRule
from backend.util.database import ChubDB
from backend.util.file_ops import already_in_place, copy_into_place
from backend.util.helper import create_table, print_settings, progress
from backend.util.paths import get_config_dir
from backend.util.logger import Logger
from backend.util.normalization import title_listed
from backend.util.notification import NotificationManager
from backend.util.public_error import PublicError
from backend.util.scheduler import md_range_window
from backend.util.writable import (
    WriteRefused,
    destination_refused,
    log_refusals,
    nearest_existing_dir,
    writable_error,
)

# Path to bundled borders: backend/assets/borders/<holiday>/<name>.png
_BUNDLED_BORDERS_DIR = Path(__file__).resolve().parents[1] / "assets" / "borders"

# Map holiday display names ("🧧 Lunar New Year", "🎄 Christmas") to the
# folder names under assets/borders/ (alphanumeric, lowercase, no spaces).
# The mapping is generated from the display name by stripping non-ASCII,
# lowercasing, removing apostrophes/spaces. If a holiday's preset folder
# isn't in assets/borders/, image mode silently degrades to color mode.
_HOLIDAY_FOLDER_OVERRIDES = {
    "new year's day": "newyear",
    "lunar new year": "lunarnewyear",
    "valentine's day": "valentines",
    "st. patrick's day": "stpatricks",
    "easter": "easter",
    "mother's day": "mothersday",
    "father's day": "fathersday",
    "pride": "pride",
    "independence day": "independence",
    "labor day": "labor",
    "halloween": "halloween",
    "thanksgiving": "thanksgiving",
    "christmas": "christmas",
}

logging.getLogger("PIL").setLevel(logging.WARNING)

# Many poster sets carry a white edge this wide; a thinner border still crops it.
_MIN_CROP = 26
_V = TypeVar("_V")
RGB = Tuple[int, int, int]
# A style's pick for one poster: its art path, its colour, a gradient's stops, or None.
Variant = Union[str, RGB, Tuple[RGB, ...], None]
# Supersampling of the rounded corners' anti-aliased arcs.
_ARC_SAMPLES = 4


def crop_width(border_width: int) -> int:
    """Pixels cropped from each edge: at least _MIN_CROP, none for width 0."""
    return max(border_width, _MIN_CROP) if border_width else 0


def pick_variant(key: str, variants: Sequence[_V]) -> Optional[_V]:
    """The variant for the poster made from source ``key``, the same on every run."""
    if not variants:
        return None
    # Not crc32: it is linear, so paths one digit apart (Season01, Season02) cluster
    digest = hashlib.blake2b(os.fsencode(key), digest_size=8).digest()
    return variants[int.from_bytes(digest, "big") % len(variants)]


def hex_color(rgb: Sequence[int]) -> str:
    """``rgb`` as #rrggbb."""
    return "#" + "".join(f"{c:02x}" for c in rgb)


def poster_size(row: dict) -> Tuple[int, int]:
    """Album covers are square; every other poster is 1000x1500."""
    return (1000, 1000) if row.get("asset_type") == "album" else (1000, 1500)


@dataclass(frozen=True)
class BandLook:
    """How a colour band is drawn: a gradient, an inner edge, rounded inner corners."""

    gradient: str = ""  # its direction; "" = one colour per poster
    edge: str = ""  # "glow" or "fade"; "" = none
    edge_width: int = 8
    glow: RGB = (0, 0, 0)
    glow_alpha: int = 178
    radius: int = 0  # how far the app rounds the poster's corners

    def sig(self) -> str:
        """This look's part of the gate signature; empty for a plain band."""
        parts = [f"gradient-{self.gradient}"] if self.gradient else []
        if self.edge == "glow":
            parts.append(f"glow-{self.edge_width}-{self.glow}-{self.glow_alpha}")
        elif self.edge:
            parts.append(f"fade-{self.edge_width}")
        if self.radius:
            parts.append(f"r{self.radius}")
        return ":".join(parts)


_PLAIN = BandLook()


@dataclass(frozen=True)
class BorderStyle:
    """How a poster is bordered: themed art, else colours, else none."""

    art: Tuple[str, ...] = ()
    colors: Tuple[RGB, ...] = ()
    width: int = 0
    look: BandLook = _PLAIN

    @property
    def mode(self) -> str:
        return "image" if self.art else "color" if self.colors else "remove"

    @property
    def band(self) -> BandLook:
        """The look drawn: plain without a colour band; a gradient needs two colours."""
        if self.mode != "color" or not self.width:
            return _PLAIN
        if len(self.colors) < 2:
            return replace(self.look, gradient="")
        return self.look

    def variant(self, key: str) -> Variant:
        """The art, colour or gradient stops for the poster made from source ``key``."""
        if self.band.gradient:
            return self.colors
        return pick_variant(key, self.art or self.colors)

    def sig(self, variant: Variant, png_hash: Dict[str, str]) -> str:
        """The skip-gate signature of what this style writes with ``variant``."""
        if self.art:
            return f"image:{png_hash.get(variant, '')}"
        crop = crop_width(self.width)
        # Only a crop wider than the band changes the signature (widths 1-25).
        size = f"{self.width}" if crop == self.width else f"{self.width}/{crop}"
        if not self.colors:
            return f"remove:{size}"
        look = self.band.sig()
        return f"color:{size}:{variant}" + (f":{look}" if look else "")


def _gradient(
    size: Tuple[int, int], stops: Sequence[RGB], direction: str
) -> "Image.Image":
    """``stops`` spread evenly from the top, the left or the top-left corner."""
    down = Image.linear_gradient("L")
    across = down.transpose(Image.Transpose.TRANSPOSE)
    if direction == "diagonal":
        ramp = Image.blend(down.resize(size), across.resize(size), 0.5)
    else:
        ramp = (across if direction == "horizontal" else down).resize(size)
    steps = len(stops) - 1
    luts: List[List[int]] = [[], [], []]
    for i in range(256):
        at = i * steps / 255
        k = min(int(at), steps - 1)
        for c, lut in enumerate(luts):
            lut.append(round(stops[k][c] + (stops[k + 1][c] - stops[k][c]) * (at - k)))
    return Image.merge("RGB", [ramp.point(lut) for lut in luts])


def _edge_mask(
    size: Tuple[int, int], width: int, span: int, peak: int, radius: int
) -> "Image.Image":
    """L mask: ``peak`` on the art's rim, falling to 0 ``span`` px in."""
    w, h = size
    # The last ring must keep x1 >= x0 on art an even number of pixels across.
    span = min(span, (min(w, h) - 2 * width - 1) // 2)
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    # Nested boxes 1 px apart tile into rings; the last (alpha 0) clears the middle.
    for i in range(span + 1):
        box = (width + i, width + i, w - width - i - 1, h - width - i - 1)
        alpha = round(peak * (1 - i / span)) if span > 0 else 0
        draw.rounded_rectangle(box, radius=max(radius - i, 0), fill=alpha)
    return mask


def _art_mask(size: Tuple[int, int], width: int, radius: int) -> "Image.Image":
    """L mask: 255 over the art inside the band, its corners rounded to ``radius``."""
    w, h = size
    mask = Image.new("L", size, 0)
    mask.paste(255, (width, width, w - width, h - width))
    big = radius * _ARC_SAMPLES
    disc = Image.new("L", (big, big), 0)
    ImageDraw.Draw(disc).ellipse((0, 0, 2 * big - 1, 2 * big - 1), fill=255)
    arc = disc.reduce(_ARC_SAMPLES)
    far_x, far_y = w - width - radius, h - width - radius
    mask.paste(arc, (width, width))
    mask.paste(arc.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (far_x, width))
    mask.paste(arc.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (width, far_y))
    mask.paste(arc.transpose(Image.Transpose.ROTATE_180), (far_x, far_y))
    return mask


def _finish_band(
    out: "Image.Image", band: "Image.Image", width: int, look: BandLook
) -> "Image.Image":
    """``out`` with ``look``'s inner edge and rounded corners over the art's rim."""
    # The art's corner radius: the app's less the band, at most half the art.
    radius = min(look.radius - width, (min(out.size) - 2 * width) // 2)
    if look.edge:
        glow = look.edge == "glow"
        paint = Image.new("RGB", out.size, look.glow) if glow else band
        peak = look.glow_alpha if glow else 255
        mask = _edge_mask(out.size, width, look.edge_width, peak, max(radius, 0))
        out = Image.composite(paint, out, mask)
    if radius > 0:
        out = Image.composite(out, band, _art_mask(out.size, width, radius))
    return out


class PosterStyles(NamedTuple):
    main: BorderStyle
    season: BorderStyle
    rules: Optional[PlexRules] = None
    by_rule: Optional[Dict[int, BorderStyle]] = None  # id(rule) -> its style

    def of(self, row: dict) -> BorderStyle:
        """A season poster's own style (Specials too: season 0), else a rule's, else the main one."""
        if self._own_season(row):
            return self.season
        return (self.by_rule or {}).get(id(self.rule_of(row)), self.main)

    def rule_of(self, row: dict) -> Optional[BorderRule]:
        """The rule that styles ``row``; none for a season with its own mode."""
        if self._own_season(row) or not self.rules:
            return None
        return self.rules.pick(row)

    def _own_season(self, row: dict) -> bool:
        return row.get("season_number") is not None and self.season is not self.main


class NoPosterWritten(PublicError):
    """Every poster the run tried was refused by its destination, so the job must not report success."""

    public = "no poster could be written"


class PosterWriteRefused(WriteRefused):
    """The destination refused a finished poster (disk full, a folder that lets CHUB create but not replace)."""


def _hold(row: dict) -> Tuple[bool, str, bool]:
    """How firmly ``row`` holds its path: a pick, the newest, a source on disk."""
    picked = bool(row.get("user_confirmed"))
    stamp = (row.get("matched_at") or "") if picked else ""
    return picked, stamp, os.path.exists(row.get("original_file") or "")


def _gave_way(row: dict) -> bool:
    """Whether an artist or album has no staged file, as when an online picture goes before it."""
    return row.get("asset_type") in MUSIC_SOURCES and not row.get("renamed_file")


def _one_per_path(rows: List[dict]) -> List[dict]:
    """``rows``, one per path: newest pick, then a source on disk, then the first."""
    owner: Dict[str, dict] = {}
    for row in rows:
        path = row.get("renamed_file")
        if path and (path not in owner or _hold(row) > _hold(owner[path])):
            owner[path] = row
    return [r for r in rows if owner.get(r.get("renamed_file") or "", r) is r]


class BorderReplacerr(ChubModule):
    def __init__(self, logger: Optional[Logger] = None) -> None:
        super().__init__(logger=logger)

    def get_holiday_status(self, db: ChubDB):
        now = datetime.now()
        holidays = self.config.holidays
        default_colors = self.config.border_colors

        last_status = db.holiday.get_status()
        last_active_holiday = last_status["last_active_holiday"]

        current_holiday = None
        border_colors = None
        border_paths: List[str] = []
        holiday_item = self._active_holiday(holidays, now)
        if holiday_item is not None:
            current_holiday = holiday_item.name
            color_list = getattr(holiday_item, "colors", default_colors)
            if isinstance(color_list, str):
                color_list = [color_list]
            border_colors = [self.convert_to_rgb(c) for c in color_list]
            border_names = getattr(holiday_item, "borders", []) or []
            border_paths = self._resolve_border_paths(current_holiday, border_names)

        if not border_colors and default_colors:
            border_colors = [self.convert_to_rgb(c) for c in default_colors]

        reset_all = current_holiday != last_active_holiday
        result = {
            "active_holiday": current_holiday,
            "last_active_holiday": last_active_holiday,
            "border_colors": border_colors,
            "border_paths": border_paths,
            "reset_all": reset_all,
        }
        return result

    def _active_holiday(self, holidays: Sequence[Any], now: datetime) -> Optional[Any]:
        """The active holiday with the narrowest window; the first listed on a tie."""
        best: Optional[Tuple[timedelta, Any]] = None
        for holiday_item in holidays:
            schedule = holiday_item.schedule
            if not schedule or not schedule.startswith("range("):
                continue
            # A single malformed holiday entry must not abort the whole run /
            # crash the preview API — skip it with a warning instead.
            try:
                window = md_range_window(schedule[len("range(") : -1], now)
            except (ValueError, AttributeError) as e:
                self.logger.warning(
                    f"Skipping holiday '{holiday_item.name}': invalid schedule "
                    f"{schedule!r} ({e})"
                )
                continue
            if window is not None and (best is None or window < best[0]):
                best = (window, holiday_item)
        return best[1] if best else None

    def _holiday_folder(self, holiday_name: str) -> Optional[str]:
        """Map a preset display name to its assets/borders/ subfolder."""
        if not holiday_name:
            return None
        # Strip emojis and whitespace, lowercase
        cleaned = re.sub(r"[^\x00-\x7f]", "", holiday_name).strip().lower()
        if cleaned in _HOLIDAY_FOLDER_OVERRIDES:
            return _HOLIDAY_FOLDER_OVERRIDES[cleaned]
        # Best-effort fallback: alphanumeric only, no spaces
        return re.sub(r"[^a-z0-9]", "", cleaned) or None

    def _resolve_border_paths(self, holiday_name: str, names: List[str]) -> List[str]:
        """Paths of ``names`` in config/borders, else the bundled set; misses warn."""
        folder = self._holiday_folder(holiday_name)
        if not folder or not names:
            return []
        user_dir = Path(get_config_dir()) / "borders" / folder
        bundled_dir = _BUNDLED_BORDERS_DIR / folder
        resolved: List[str] = []
        for raw in names:
            # Allow with-or-without ".png" in config
            stem = Path(raw).stem
            user_path = user_dir / f"{stem}.png"
            bundled_path = bundled_dir / f"{stem}.png"
            if user_path.is_file():
                resolved.append(str(user_path))
            elif bundled_path.is_file():
                resolved.append(str(bundled_path))
            elif self.logger:
                self.logger.warning(
                    f"Border '{raw}' not found for holiday '{holiday_name}' — "
                    f"checked {user_path} and {bundled_path}"
                )
        return resolved

    def convert_to_rgb(self, hex_color: str) -> Tuple[int, int, int]:
        hex_color = hex_color.strip("#")
        if len(hex_color) == 3:
            hex_color = "".join(c * 2 for c in hex_color)
        try:
            color_code = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            self.logger.error(
                f"Invalid hex color '{hex_color}'; defaulting to white"
            )
            return (255, 255, 255)
        return color_code

    def poster_styles(
        self,
        cfg: BorderReplacerrConfig,
        colors: Optional[Sequence[RGB]],
        art: Sequence[str],
        rules: Optional[PlexRules] = None,
    ) -> PosterStyles:
        """The run's styles: ``colors``/``art`` for posters, a rule's colours and width over them; a season's own mode ignores both."""
        look = self.band_look(cfg)
        main = BorderStyle(tuple(art), tuple(colors or ()), cfg.border_width, look)
        by_rule = {
            id(rule): replace(
                main,
                art=(),
                colors=tuple(self.convert_to_rgb(c) for c in rule.colors),
                width=cfg.border_width if rule.width is None else rule.width,
            )
            for rule in (rules.rules if rules else [])
        }
        mode = cfg.season_border_mode
        if mode == "inherit":
            return PosterStyles(main, main, rules, by_rule)
        own = cfg.season_border_colors if mode == "colors" else []
        width = cfg.season_border_width
        season = BorderStyle(
            colors=tuple(self.convert_to_rgb(c) for c in own),
            width=cfg.border_width if width is None else width,
            look=look,
        )
        return PosterStyles(main, season, rules, by_rule)

    def band_look(self, cfg: BorderReplacerrConfig) -> BandLook:
        """The look of every colour band ``cfg`` asks for."""
        return BandLook(
            gradient="" if cfg.band_style == "solid" else cfg.gradient_direction,
            edge="" if cfg.inner_edge == "none" else cfg.inner_edge,
            edge_width=cfg.inner_edge_width,
            glow=self.convert_to_rgb(cfg.glow_color),
            glow_alpha=round(cfg.glow_opacity * 255 / 100),
            radius=cfg.corner_radius,
        )

    @staticmethod
    def _safe_stat(path: str, follow_symlinks: bool = True):
        """os.stat(path) or None if it can't be stat'd."""
        try:
            return os.stat(path, follow_symlinks=follow_symlinks)
        except OSError:
            return None

    @staticmethod
    def _file_digest(path: str) -> str:
        """MD5 of a file's bytes (used to fingerprint border PNGs)."""
        h = hashlib.md5()
        try:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
        except OSError:
            return ""
        return h.hexdigest()

    @staticmethod
    def _file_stats(src: os.stat_result, out: os.stat_result) -> dict:
        """The source and output (mtime, size) a border_state row records."""
        return {
            "source_mtime": src.st_mtime,
            "source_size": src.st_size,
            "output_mtime": out.st_mtime,
            "output_size": out.st_size,
        }

    def _unchanged_since(
        self, prev: Optional[dict], sig: str, src: os.stat_result, renamed_file: str
    ) -> bool:
        """True when neither file changed since the last pass bordered them with ``sig``."""
        if not prev or prev["variant_sig"] != sig:
            return False
        # lstat: a link (a symlink run's) is compared as itself, not as its target.
        out = self._safe_stat(renamed_file, follow_symlinks=False)
        if out is None:
            return False
        return all(prev[k] == v for k, v in self._file_stats(src, out).items())

    def _gate_state(
        self,
        src: os.stat_result,
        out: Optional[os.stat_result],
        renamed_file: str,
        sig: str,
        now_iso: str,
    ) -> Optional[dict]:
        """The row that lets the next pass skip this poster; None without an output stat."""
        if out is None:
            return None
        return {
            "renamed_file": renamed_file,
            **self._file_stats(src, out),
            "variant_sig": sig,
            "updated_at": now_iso,
        }

    def _save_if_changed(self, out_img: "Image.Image", renamed_file: str) -> bool:
        """Write ``out_img`` to ``renamed_file`` if the bytes changed or a link is there; True if written."""
        try:
            return self._replace_if_changed(out_img, renamed_file)
        except OSError as e:
            raise PosterWriteRefused(renamed_file, e) from e

    def _replace_if_changed(self, out_img: "Image.Image", renamed_file: str) -> bool:
        dest_dir = os.path.dirname(renamed_file)
        os.makedirs(dest_dir, exist_ok=True)
        suffix = os.path.splitext(renamed_file)[1] or ".jpg"
        # Temp in dest_dir: os.replace is only atomic within one filesystem.
        fd, tmp_path = tempfile.mkstemp(prefix=".border-", suffix=suffix, dir=dest_dir)
        os.close(fd)
        try:
            out_img.save(tmp_path)
            # shallow=False: never trust a size+mtime match over the bytes; a link is
            # replaced even when its target matches.
            if (
                not os.path.exists(renamed_file)
                or os.path.islink(renamed_file)
                or not filecmp.cmp(renamed_file, tmp_path, shallow=False)
            ):
                os.replace(tmp_path, renamed_file)
                return True
            os.remove(tmp_path)
            return False
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    # Best-effort cleanup of our own temp file; failing to
                    # remove it must not mask the original error re-raised below.
                    pass
            raise

    def replace_borders_with_image(
        self,
        original_file: str,
        renamed_file: str,
        border_image_path: str,
        target_size: Tuple[int, int] = (1000, 1500),
    ) -> bool:
        """Composite a PNG border over a poster at ``target_size``.

        The border PNG must have an opaque decorated outer ring and a
        transparent rectangular center where the poster shows through. Final
        output is ``target_size`` RGB — portrait 1000×1500 for posters/artist
        art, square 1000×1000 for album covers.
        """
        try:
            with Image.open(original_file) as image:
                # Skip the resample when the source is already target size
                # (often, since our own output is the same size).
                if image.size != target_size:
                    image = image.resize(target_size)
                poster = image.convert("RGBA")
            with Image.open(border_image_path) as border:
                overlay = border.convert("RGBA")
                if overlay.size != target_size:
                    overlay = overlay.resize(target_size)
            out_img = Image.alpha_composite(poster, overlay).convert("RGB")
            if self._save_if_changed(out_img, renamed_file):
                self.logger.debug(
                    f"Composited border: {os.path.basename(original_file)} "
                    f"+ {os.path.basename(border_image_path)} → "
                    f"{os.path.basename(renamed_file)}"
                )
                self.logger.debug(f"[BORDER_COMPOSITED] {renamed_file}")
                return True
            self.logger.debug(
                f"No border update needed for {os.path.basename(renamed_file)}"
            )
            return False
        except PosterWriteRefused:
            # run() counts these apart from bad images; see _process_or_refuse.
            raise
        except Exception as e:
            self.logger.error(
                f"Error compositing image border on "
                f"{os.path.basename(original_file)}: {e}"
            )
            # None = failure (distinct from False = no change needed) so run()
            # can tally it instead of silently counting it as processed.
            return None

    def replace_borders(
        self,
        original_file,
        renamed_file,
        border_color,
        border_width,
        target_size: Tuple[int, int] = (1000, 1500),
        look: BandLook = _PLAIN,
    ):
        """Crop the old edge; paint a ``look`` band of ``border_color`` or stops."""
        try:
            with Image.open(original_file) as image:
                width, height = image.size
                crop = crop_width(border_width)
                cropped = image.crop((crop, crop, width - crop, height - crop))
                inner = (width - 2 * border_width, height - 2 * border_width)
                if cropped.size != inner:
                    # A crop wider than the band: fill its inside without stretching.
                    cropped = ImageOps.fit(cropped, inner)
                if look.gradient:
                    band = _gradient((width, height), border_color, look.gradient)
                else:
                    band = Image.new("RGB", (width, height), border_color)
                out_img = band.copy() if look.edge or look.radius else band
                out_img.paste(cropped, (border_width, border_width))
                out_img = _finish_band(out_img, band, border_width, look)
                if out_img.size != target_size:
                    out_img = out_img.resize(target_size)
                out_img = out_img.convert("RGB")

                if self._save_if_changed(out_img, renamed_file):
                    self.logger.debug(
                        f"Replaced border: {os.path.basename(original_file)} → {os.path.basename(renamed_file)}"
                    )
                    self.logger.debug(f"[BORDER_REPLACED] {renamed_file}")
                    return True
                else:
                    self.logger.debug(
                        f"No border update needed for {os.path.basename(renamed_file)}"
                    )
                    return False
        except PosterWriteRefused:
            raise
        except Exception as e:
            self.logger.error(
                f"Error replacing border on {os.path.basename(original_file)}: {e}"
            )
            return None  # None = failure (vs False = no change needed)

    def remove_borders(
        self,
        original_file,
        renamed_file,
        border_width,
        target_size: Tuple[int, int] = (1000, 1500),
    ):
        try:
            with Image.open(original_file) as image:
                width, height = image.size
                crop = crop_width(border_width)
                cropped = image.crop((crop, crop, width - crop, height - crop))
                if cropped.size != target_size:
                    cropped = cropped.resize(target_size)
                cropped = cropped.convert("RGB")

                if self._save_if_changed(cropped, renamed_file):
                    self.logger.debug(
                        f"Removed border: {os.path.basename(original_file)} → {os.path.basename(renamed_file)}"
                    )
                    self.logger.debug(f"[BORDER_REMOVED] {renamed_file}")
                    return True
                else:
                    self.logger.debug(
                        f"No border update needed for {os.path.basename(renamed_file)}"
                    )
                    return False
        except PosterWriteRefused:
            raise
        except Exception as e:
            self.logger.error(
                f"Error removing border on {os.path.basename(original_file)}: {e}"
            )
            return None  # None = failure (vs False = no change needed)

    def render_poster(
        self, style: BorderStyle, variant: Variant, src: str, dest: str, size: Tuple[int, int]
    ) -> Optional[bool]:
        """Write ``dest`` from ``src`` in ``style``: True written, False unchanged, None failed."""
        if style.art:
            return self.replace_borders_with_image(src, dest, variant, size)
        if style.colors:
            return self.replace_borders(
                src, dest, variant, style.width, size, style.band
            )
        return self.remove_borders(src, dest, style.width, size)

    def _asset_excluded(self, asset: dict) -> bool:
        """True if this asset should be skipped per exclusion_list /
        ignore_folders. Logs a debug line so the user can see why."""
        title = asset.get("title")
        if title_listed(title, self.config.exclusion_list):
            self.logger.debug(f"Skipping '{title}' (in exclusion_list).")
            return True
        if (
            self.config.ignore_folders
            and asset.get("folder") in self.config.ignore_folders
        ):
            self.logger.debug(f"Skipping '{title}' (folder in ignore_folders).")
            return True
        return False

    def _rule_skips(self, asset: dict, rules: Optional[PlexRules]) -> Optional[BorderRule]:
        """The skip rule that leaves ``asset`` unbordered, logged; else None."""
        rule = rules.pick(asset) if rules else None
        if rule is None or rule.mode != "skip":
            return None
        self.logger.debug(f"Skipping '{asset.get('title')}' (border rule '{rule.name}').")
        return rule

    def _stage_unbordered(self, asset: dict, refusals: List[PosterWriteRefused]) -> str:
        """Copy an excluded asset's source; returns copied/in place/skipped/failed."""
        src = asset.get("original_file")
        dest = asset.get("renamed_file")
        if not src or not dest or self.config.dry_run or not os.path.exists(src):
            return "skipped"
        if self._in_place(src, dest):
            return "in place"
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            copy_into_place(src, dest, keep_mode=False)
            self.logger.debug(f"[EXCLUDED_COPY] {dest} ← {src} (unbordered)")
        except OSError as e:
            if not os.path.exists(src):
                return "skipped"  # gone mid-run, as a bordered poster's skips
            if destination_refused(e, dest):
                refusals.append(PosterWriteRefused(dest, e))
                self.logger.debug(str(refusals[-1]))
            else:
                self.logger.error(
                    f"Could not stage excluded asset '{asset.get('title')}': {e}"
                )
            return "failed"
        return "copied"

    def _stage_excluded(
        self, excluded: List[dict], refusals: List[PosterWriteRefused]
    ) -> Tuple[int, List[str], int]:
        """Stage each excluded asset: (copies tried, the files not written, already in place)."""
        outcomes = [self._stage_unbordered(a, refusals) for a in excluded]
        failed = [a["renamed_file"] for a, how in zip(excluded, outcomes) if how == "failed"]
        staged = Counter(outcomes)
        return staged["copied"] + staged["failed"], failed, staged["in place"]

    @staticmethod
    def _in_place(src: str, dest: str) -> bool:
        try:
            return os.path.exists(dest) and already_in_place(src, dest, "copy")
        except OSError:
            return False  # copy: unreadable dest is replaced, unreadable src fails

    def _split_rule_skips(
        self, assets: list, excluded: list, rules: Optional[PlexRules]
    ) -> Tuple[list, list, List[BorderRule]]:
        """(posters to border, ``excluded`` plus those a skip rule leaves unbordered, each one's skip rule)."""
        kept, skipped, skipped_by = [], [], []
        for asset in assets:
            rule = self._rule_skips(asset, rules)
            if rule is None:
                kept.append(asset)
            else:
                skipped.append(asset)
                skipped_by.append(rule)
        return kept, [*excluded, *skipped], skipped_by

    def _log_rule_summary(
        self, rules: Optional[PlexRules], skipped_by: List[BorderRule], styles: PosterStyles, assets: list
    ) -> None:
        """Posters per rule, from each poster's skip rule or style; nothing without rules."""
        if rules:
            self.logger.info(rules.summary([*skipped_by, *map(styles.rule_of, assets)], assets))

    def _collect_matched_assets(self, db) -> Tuple[list, list]:
        """Matched rows incl. moved posters, one per staged path: (border, excluded)."""
        assets: list = []
        excluded: list = []
        # Use .get() defensively: db rows are trusted but may be partial in
        # edge cases (e.g. a row mid-write); a missing key skips the row rather
        # than crashing the whole library pass.
        rows = [*db.media.get_all(), *db.collection.get_all()]
        matched = [r for r in rows if r.get("matched") == 1 and not _gave_way(r)]
        for row in _one_per_path(matched):
            (excluded if self._asset_excluded(row) else assets).append(row)
        return assets, excluded

    @staticmethod
    def _should_process_all(manifest, process_all: bool, reset_all: bool) -> bool:
        """Decide whether to border the full matched library vs only the
        manifest subset.

        Full library when: the caller asked (process_all, e.g. a renamerr
        full run), or the holiday state just changed (reset_all), or no
        manifest was supplied (standalone module run). Otherwise the
        manifest subset (webhook/adhoc imports)."""
        return bool(process_all or reset_all or manifest is None)

    def _split_unwritable(self, work: list) -> Tuple[list, int, Optional[OSError]]:
        """(work CHUB can write, posters refused, first refusal); one ERROR per refused folder."""
        verdicts: Dict[str, Optional[OSError]] = {}
        refused: Dict[str, int] = {}
        kept = []
        for item in work:
            folder = nearest_existing_dir(os.path.dirname(item[0]["renamed_file"]))
            if folder not in verdicts:
                verdicts[folder] = writable_error(folder)
            if verdicts[folder] is None:
                kept.append(item)
            else:
                refused[folder] = refused.get(folder, 0) + 1
        for folder, count in refused.items():
            self.logger.error(
                f"{verdicts[folder].strerror} Skipped {count} poster(s) that go there."
            )
        first = verdicts[next(iter(refused))] if refused else None
        return kept, sum(refused.values()), first

    def _log_completion(
        self, tally: Dict[str, int], attempted: int, all_failed: bool
    ) -> None:
        """The run's verdict line: INFO, WARNING on failures, ERROR when all_failed."""
        failed, skipped = tally["failed"], tally["skipped"]
        changed = [f"{tally[k]} {k}" for k in ("replaced", "removed") if tally[k]]
        if all_failed:
            self.logger.error(
                f"Border replacerr failed: all {failed} poster(s) it tried failed, "
                f"{skipped} skipped — see the ERROR lines above."
            )
        elif failed:
            self.logger.warning(
                f"Border replacerr finished with errors: {failed} of {attempted} "
                f"poster(s) it tried failed, {', '.join(changed) or 'no borders changed'}, "
                f"{skipped} skipped — see the ERROR lines above."
            )
        elif changed:
            self.logger.info(
                f"Border replacerr completed: {tally['processed']} processed, {', '.join(changed)}, {skipped} skipped."
            )
        else:
            self.logger.info(
                f"Border replacerr completed: {tally['processed']} processed, {skipped} skipped. No borders changed."
            )

    def run(
        self,
        manifest: Optional[dict] = None,
        process_all: bool = False,
        manifest_only: bool = False,
    ) -> Optional[Dict[str, int]]:
        """Re-border the run's posters; returns the counts and ``dry_run``, or None when there were none to process."""
        # manifest_only is a HARD restriction for the plex apply path: staged
        # files live in a per-run temp dir and only manifest assets upload, so
        # a full-library sweep (process_all, a holiday reset_all edge, or a
        # missing manifest) would re-encode skipped posters into dead temp
        # paths from prior runs — recreating and leaking those dirs for
        # nothing. It overrides every full-library trigger.
        if manifest_only:
            manifest = manifest or {"media_cache": [], "collections_cache": []}
        with ChubDB(logger=self.logger) as db:
            if self.config.log_level.lower() == "debug":
                print_settings(self.logger, self.config)

            results = self.get_holiday_status(db=db)
            reset_all = results["reset_all"]
            active_holiday = results["active_holiday"]

            assets = []
            excluded: List[dict] = []
            processed = 0
            replaced = 0
            removed = 0
            skipped = 0
            failed_files: List[str] = []  # the posters this run could not write
            gate_skipped = 0
            if not manifest_only and self._should_process_all(
                manifest, process_all, reset_all
            ):
                self.logger.debug(
                    "Full-library border pass: reprocessing all matched media "
                    "and collections (includes already-moved posters)."
                )
                assets, excluded = self._collect_matched_assets(db)
            else:
                all_ids = [("media_cache", i) for i in manifest["media_cache"]] + [
                    ("collections_cache", i) for i in manifest["collections_cache"]
                ]
                for source, asset_id in all_ids:
                    if source == "media_cache":
                        asset = db.media.get_by_id(asset_id)
                    else:
                        asset = db.collection.get_by_id(asset_id)
                    if not asset:
                        self.logger.warning(
                            f"Asset ID {asset_id} not found in {source}. Skipping."
                        )
                        continue
                    (excluded if self._asset_excluded(asset) else assets).append(asset)
            # Before any write: rules Plex can't answer stop the run (BorderRulesUnreadable).
            rules = load_plex_rules(self.config.rules, assets, self.full_config, self.logger)
            assets, excluded, skipped_by = self._split_rule_skips(assets, excluded, rules)
            border_colors = results["border_colors"]
            border_paths = results.get("border_paths") or []
            styles = self.poster_styles(self.config, border_colors, border_paths, rules)
            self._log_rule_summary(rules, skipped_by, styles, assets)

            write_refusals: List[PosterWriteRefused] = []
            # Excluded from borders, not from posters: the raw source still
            # reaches its destination or the Plex uploader.
            stage_tried, stage_failed, stage_unchanged = self._stage_excluded(
                excluded, write_refusals
            )
            if not assets and not stage_failed:
                self.logger.info("No assets to process for border replacerr.")
                db.holiday.set_status(active_holiday)
                return None

            dry_run = self.config.dry_run

            self.logger.debug(f"Total assets to process: {len(assets)}")
            if border_paths:
                self.logger.debug(
                    f"Border mode: image ({len(border_paths)} variants) — "
                    f"{', '.join(os.path.basename(p) for p in border_paths)}"
                )
            elif border_colors:
                self.logger.debug(
                    f"Border mode: color — "
                    f"{', '.join(map(hex_color, border_colors))}"
                )
            else:
                self.logger.debug("Border mode: removing borders")
            self.logger.debug(f"Band look: {styles.main.band.sig() or 'plain'}")
            if styles.season is not styles.main:
                self.logger.debug(
                    f"Season posters: {styles.season.mode}, {styles.season.width}px"
                )

            if assets:
                self.logger.info(f"Processing {len(assets)} posters, please wait...")
            # Collect each poster whose border actually changed so the user
            # can see exactly which titles were touched without flipping to
            # DEBUG. Skips dry-run because `result=True` there is unconditional
            # and the list would just be every input.
            changes: List[Dict[str, str]] = []

            # Skip-gate (see _unchanged_since); off on dry run, which reports what
            # WOULD happen.
            gate_enabled = not dry_run
            state_map = db.border.get_all_map() if gate_enabled else {}

            # Hash each border PNG's bytes once so swapping a PNG's contents
            # (same filename) invalidates the gate.
            png_hash = (
                {p: self._file_digest(p) for p in border_paths} if border_paths else {}
            )

            # Pre-filter: drop assets missing file info (tally skipped), give each
            # survivor its style and variant, then apply the skip-gate.
            work: List[Tuple[dict, BorderStyle, Variant, str]] = []
            # Stat'd before the encode reads it: a source replaced mid-pass is
            # bordered again next run.
            source_stats: Dict[str, os.stat_result] = {}
            for asset in assets:
                if not asset.get("original_file") or not asset.get("renamed_file"):
                    self.logger.warning(
                        f"Asset '{asset.get('title')}' missing file info. Skipping."
                    )
                    skipped += 1
                    continue
                src = self._safe_stat(asset["original_file"])
                if src is None:
                    # Full-library sweeps re-encounter posters whose source was
                    # since removed (gdrive cleanup, one-time drops). Skip them
                    # quietly instead of letting the encoder fail and tallying a
                    # scary 'failed' every run.
                    self.logger.debug(
                        f"Skipping '{asset.get('title')}' — source poster missing "
                        f"on disk ({asset['original_file']})."
                    )
                    skipped += 1
                    continue
                style = styles.of(asset)
                variant = style.variant(asset["original_file"])
                sig = style.sig(variant, png_hash)
                renamed_file = asset["renamed_file"]
                if gate_enabled and self._unchanged_since(
                    state_map.get(renamed_file), sig, src, renamed_file
                ):
                    gate_skipped += 1
                    processed += 1
                    continue
                source_stats[renamed_file] = src
                work.append((asset, style, variant, sig))

            attempted = len(work) + stage_tried
            refused, refusal = 0, None
            # Dry run writes nothing, so a read-only destination is fine there.
            planned = [item[0]["renamed_file"] for item in work]
            if not dry_run:
                work, refused, refusal = self._split_unwritable(work)
            writable = {item[0]["renamed_file"] for item in work}
            failed_files += [f for f in planned if f not in writable] + stage_failed
            processed += refused + stage_tried

            def _process(item: Tuple[dict, BorderStyle, Variant, str]):
                """Border one poster in its row's style.

                Returns:
                    (result, title, action, detail, output_stat, renamed_file, sig);
                    result is True (written), False (unchanged) or None (failed).
                """
                asset, style, variant, sig = item
                renamed_file = asset["renamed_file"]
                title = asset["title"]
                if style.art:
                    action, detail = "composited", os.path.basename(variant)
                    would = f"composite {detail} onto"
                elif style.colors:
                    detail = "gradient" if style.band.gradient else variant
                    action, would = "replaced", "replace border for"
                else:
                    action, detail, would = "removed", "", "remove border for"
                if dry_run:
                    self.logger.debug(f"[DRY RUN] Would {would}: {renamed_file}")
                    return True, title, action, detail, None, renamed_file, sig
                result = self.render_poster(
                    style,
                    variant,
                    asset["original_file"],
                    renamed_file,
                    poster_size(asset),
                )
                # lstat now, not when the result is read: pool.map can hold a result
                # behind slower posters while another writer replaces the output.
                out = self._safe_stat(renamed_file, follow_symlinks=False)
                return result, title, action, detail, out, renamed_file, sig

            def _process_or_refuse(item: Tuple[dict, BorderStyle, Variant, str]):
                """_process, with a refused write kept for the verdict and returned as a failure."""
                try:
                    return _process(item)
                except PosterWriteRefused as e:
                    self.logger.debug(str(e))
                    write_refusals.append(e)
                    asset, _style, _variant, sig = item
                    return None, asset["title"], "", "", None, asset["renamed_file"], sig

            # PIL releases the GIL during decode/resize/composite/encode, so a
            # thread pool gives real parallelism on the CPU-bound encode without
            # the pickling cost of processes (and self.logger keeps working).
            # dry-run forces 1 worker: no I/O, and it keeps the "Would ..." debug
            # lines in asset order. map() preserves submission order so the
            # changes table and counters stay deterministic regardless of workers.
            if dry_run:
                workers = 1
            else:
                configured = getattr(self.config, "border_workers", None)
                workers = (
                    int(configured) if configured else min(8, os.cpu_count() or 4)
                )
                workers = max(1, min(workers, len(work) or 1))

            # Refresh each processed asset's gate state (mtime/size of the source and
            # output files + the signature it was made with) so the next run can skip it.
            # Keyed by the output path (stable per-asset identity). Recorded for
            # written (True) and unchanged (False) results, not failures (None) —
            # failures should retry next run. Timestamp computed once.
            from datetime import timezone

            now_iso = datetime.now(timezone.utc).isoformat()
            new_states: List[dict] = []
            total_work = len(work)
            # Bar counter; `processed` also counts gate-skipped assets `work` excludes.
            done = 0

            with progress(
                work,
                desc="Processing Posters",
                total=total_work,
                unit="posters",
                logger=self.logger,
            ) as bar:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for (
                        result,
                        title,
                        action,
                        detail,
                        output_stat,
                        renamed_file,
                        sig,
                    ) in pool.map(_process_or_refuse, work):
                        bar.update(1)
                        if result:
                            if action == "removed":
                                removed += 1
                            else:
                                replaced += 1
                            if not dry_run:
                                changes.append(
                                    {
                                        "title": title,
                                        "action": action,
                                        "detail": detail,
                                    }
                                )
                        elif result is None:
                            failed_files.append(renamed_file)
                        if gate_enabled and result is not None:
                            state = self._gate_state(
                                source_stats[renamed_file],
                                output_stat,
                                renamed_file,
                                sig,
                                now_iso,
                            )
                            if state:
                                new_states.append(state)
                        processed += 1
                        done += 1
                        # Jobs-page bar; no-op without job context, and maps into
                        # poster_renamerr's reserved slice when chained from it.
                        if total_work and (done % 25 == 0 or done == total_work):
                            self._report_progress(int(done / total_work * 100))

            failed = len(failed_files)
            log_refusals(self.logger, write_refusals, "poster")
            if new_states:
                db.border.bulk_record(new_states)

            if changes:
                self.logger.info("")  # Spacing
                self.logger.info(create_table([["Posters Updated"]]))
                for change in changes:
                    if change["action"] == "composited":
                        self.logger.info(
                            f"  {change['title']} — composited {change['detail']}"
                        )
                    elif change["action"] == "replaced":
                        self.logger.info(
                            f"  {change['title']} — border replaced ({change['detail']})"
                        )
                    elif change["action"] == "removed":
                        self.logger.info(f"  {change['title']} — border removed")

            self.logger.info("")  # Spacing
            self.logger.info(create_table([["Border Replacerr Summary"]]))
            summary_table = [
                ["Processed", processed],
                ["Skipped", skipped],
            ]
            if gate_skipped:
                summary_table.append(["Unchanged (gate)", gate_skipped])
            if failed:
                summary_table.append(["Failed", failed])
            if replaced:
                summary_table.append(["Borders replaced", replaced])
            elif removed:
                summary_table.append(["Borders removed", removed])
            else:
                summary_table.append(["Borders changed", 0])
            for row in summary_table:
                self.logger.info(f"{row[0]:<20}: {row[1]}")

            refused += len(write_refusals)
            refusal = refusal or next(iter(write_refusals), None)
            unchanged = gate_skipped or stage_unchanged
            all_failed = bool(failed) and failed == attempted and not unchanged
            counts = {
                "processed": processed,
                "replaced": replaced,
                "removed": removed,
                "skipped": skipped,
                "failed": failed,
            }
            self._log_completion(counts, attempted, all_failed)
            self.logger.info(
                f"   → {processed} processed, {replaced} replaced, {removed} removed, "
                f"{skipped} skipped, {failed} failed"
            )
            self.logger.info("")

            # Before set_status: nothing was written, so a holiday switch stays pending.
            if all_failed and refused == failed:
                raise NoPosterWritten(
                    f"All {failed} poster(s) border replacerr tried were refused by their destination"
                ) from refusal

            db.holiday.set_status(active_holiday)

            # Notify — skipped on dry-run or if nothing changed (no-op runs
            # don't need to spam every cron).
            if not getattr(self.config, "dry_run", False) and (replaced or removed):
                try:
                    manager = NotificationManager(
                        self.full_config, self.logger, module_name="border_replacerr"
                    )
                    manager.send_notification(
                        {
                            "processed": processed,
                            "skipped": skipped,
                            "replaced": replaced,
                            "removed": removed,
                            "failed": failed,
                            "active_holiday": active_holiday,
                        }
                    )
                except Exception as e:
                    self.logger.warning(f"border_replacerr notification failed: {e}")
            return {**counts, "dry_run": bool(dry_run), "failed_files": failed_files}
