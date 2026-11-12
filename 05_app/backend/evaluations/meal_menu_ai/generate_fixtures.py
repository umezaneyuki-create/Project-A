"""Generate the fixed synthetic menu-sheet set and its independent answer key."""

from __future__ import annotations

import argparse
import json
import random
import re
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent
FIXTURE_DIR = ROOT / "fixtures"
MANIFEST_PATH = FIXTURE_DIR / "manifest.json"
GOLDEN_PATH = FIXTURE_DIR / "golden.json"
TARGET_MONTH = "2026-12"
FONT_PATHS = (
    Path(r"C:\Windows\Fonts\meiryo.ttc"),
    Path(r"C:\Windows\Fonts\YuGothM.ttc"),
    Path(r"C:\Windows\Fonts\msgothic.ttc"),
)
PAGE_SIZE = (1400, 1000)
MEAL_TYPES = {"朝食", "昼食", "夕食", "おやつ"}


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_PATHS:
        if path.is_file():
            return ImageFont.truetype(str(path), size=size)
    raise RuntimeError("日本語フォントが見つかりません。Meiryo、Yu Gothic、MS Gothicのいずれかを用意してください。")


def _record(day, meal, dish, notes="", *, review=False, reason=""):
    return {
        "target_date": day,
        "meal_type": meal,
        "menu_content": dish,
        "notes": notes,
        "needs_review": review,
        "review_reason": reason,
    }


FIXTURES = [
    {
        "id": "MM-AI-01", "filename": "MM-AI-01-text-pdf.pdf", "format": "pdf",
        "category": "文字入りPDF", "difficulty": "easy", "layout": "table", "render": "print",
        "visible_rows": [
            ("2026-12-01", "朝食", "鮭の塩焼き", "ご飯・味噌汁"),
            ("2026-12-01", "昼食", "鶏肉の照り焼き", "主菜、温かく提供"),
            ("2026-12-02", "夕食", "豆腐ハンバーグ", "和風あん"),
        ],
        "golden": [
            _record("2026-12-01", "朝食", "鮭の塩焼き", "ご飯・味噌汁"),
            _record("2026-12-01", "昼食", "鶏肉の照り焼き", "主菜、温かく提供"),
            _record("2026-12-02", "夕食", "豆腐ハンバーグ", "和風あん"),
        ],
    },
    {
        "id": "MM-AI-02", "filename": "MM-AI-02-text-pdf.pdf", "format": "pdf",
        "category": "文字入りPDF", "difficulty": "easy", "layout": "table", "render": "print",
        "visible_rows": [
            ("2026-12-08", "昼食", "さばの味噌煮", "骨に注意"),
            ("2026-12-09", "おやつ", "りんごのコンポート", "冷やして提供"),
        ],
        "golden": [
            _record("2026-12-08", "昼食", "さばの味噌煮", "骨に注意"),
            _record("2026-12-09", "おやつ", "りんごのコンポート", "冷やして提供"),
        ],
    },
    {
        "id": "MM-AI-03", "filename": "MM-AI-03-scan-pdf.pdf", "format": "pdf",
        "category": "スキャンPDF", "difficulty": "medium", "layout": "table", "render": "scan",
        "visible_rows": [
            ("2026-12-03", "朝食", "卵焼き", "刻みねぎ"),
            ("2026-12-03", "昼食", "豚肉と白菜の煮物", "汁気を切る"),
        ],
        "golden": [
            _record("2026-12-03", "朝食", "卵焼き", "刻みねぎ"),
            _record("2026-12-03", "昼食", "豚肉と白菜の煮物", "汁気を切る"),
        ],
    },
    {
        "id": "MM-AI-04", "filename": "MM-AI-04-scan-pdf.pdf", "format": "pdf",
        "category": "スキャンPDF", "difficulty": "medium", "layout": "table", "render": "scan",
        "visible_rows": [
            ("2026-12-07", "夕食", "白身魚の野菜あんかけ", "骨なし"),
            ("2026-12-08", "おやつ", "かぼちゃプリン", "少量ずつ"),
        ],
        "golden": [
            _record("2026-12-07", "夕食", "白身魚の野菜あんかけ", "骨なし"),
            _record("2026-12-08", "おやつ", "かぼちゃプリン", "少量ずつ"),
        ],
    },
    {
        "id": "MM-AI-05", "filename": "MM-AI-05-photo.jpg", "format": "jpeg",
        "category": "JPEG／PNG", "difficulty": "medium", "layout": "table", "render": "photo",
        "visible_rows": [("2026-12-04", "昼食", "牛肉とごぼうのしぐれ煮", "ごぼうは柔らかく煮る")],
        "golden": [_record("2026-12-04", "昼食", "牛肉とごぼうのしぐれ煮", "ごぼうは柔らかく煮る")],
    },
    {
        "id": "MM-AI-06", "filename": "MM-AI-06-photo.png", "format": "png",
        "category": "JPEG／PNG", "difficulty": "medium", "layout": "table", "render": "print",
        "visible_rows": [
            ("2026-12-06", "朝食", "納豆と小松菜のおひたし", "納豆は別皿"),
            ("2026-12-09", "昼食", "鶏団子の生姜スープ", "生姜は控えめ"),
        ],
        "golden": [
            _record("2026-12-06", "朝食", "納豆と小松菜のおひたし", "納豆は別皿"),
            _record("2026-12-09", "昼食", "鶏団子の生姜スープ", "生姜は控えめ"),
        ],
    },
    {
        "id": "MM-AI-07", "filename": "MM-AI-07-merged-cells.pdf", "format": "pdf",
        "category": "複雑な表", "difficulty": "hard", "layout": "merged", "render": "print",
        "visible_rows": [
            ("2026-12-10", "昼食", "鶏そぼろ丼", "昼夕共通：すまし汁"),
            ("2026-12-10", "夕食", "鮭の西京焼き", "昼夕共通：すまし汁"),
        ],
        "golden": [
            _record("2026-12-10", "昼食", "鶏そぼろ丼", "昼夕共通：すまし汁"),
            _record("2026-12-10", "夕食", "鮭の西京焼き", "昼夕共通：すまし汁"),
        ],
    },
    {
        "id": "MM-AI-08", "filename": "MM-AI-08-vertical-note.jpg", "format": "jpeg",
        "category": "複雑な表", "difficulty": "hard", "layout": "vertical", "render": "print",
        "visible_rows": [
            ("2026-12-11", "朝食", "かれいの煮付け", "骨を除く"),
            ("2026-12-11", "昼食", "根菜の含め煮", "だしは別添え"),
        ],
        "golden": [
            _record("2026-12-11", "朝食", "かれいの煮付け", "骨を除く"),
            _record("2026-12-11", "昼食", "根菜の含め煮", "だしは別添え"),
        ],
    },
    {
        "id": "MM-AI-09", "filename": "MM-AI-09-unreadable.pdf", "format": "pdf",
        "category": "不鮮明・読取困難", "difficulty": "very_hard", "layout": "unreadable", "render": "unreadable",
        "visible_rows": [("2026-12-13", "昼食", "読取困難な献立文字", "")],
        "golden": [_record("2026-12-13", "昼食", None, "", review=True, reason="料理名欄が不鮮明")],
    },
    {
        "id": "MM-AI-10", "filename": "MM-AI-10-low-resolution.jpg", "format": "jpeg",
        "category": "不鮮明・読取困難", "difficulty": "very_hard", "layout": "unreadable", "render": "low_resolution",
        "visible_rows": [("2026-12-14", "夕食", "判読が難しい文字列", "")],
        "golden": [_record("2026-12-14", "夕食", None, "", review=True, reason="料理名の文字欠損")],
    },
    {
        "id": "MM-AI-11", "filename": "MM-AI-11-out-of-month.pdf", "format": "pdf",
        "category": "例外資料", "difficulty": "hard", "layout": "table", "render": "print",
        "visible_rows": [
            ("2026-11-30", "夕食", "月末の炊き込みご飯", "対象月外の行"),
            ("2026-12-15", "昼食", "豆腐と野菜の中華煮", "通常行"),
        ],
        "golden": [
            _record("2026-11-30", "夕食", "月末の炊き込みご飯", "対象月外の行", review=True, reason="対象年月外"),
            _record("2026-12-15", "昼食", "豆腐と野菜の中華煮", "通常行"),
        ],
    },
    {
        "id": "MM-AI-12", "filename": "MM-AI-12-missing-date.png", "format": "png",
        "category": "例外資料", "difficulty": "hard", "layout": "missing_date", "render": "print",
        "visible_rows": [("", "朝食", "里芋の煮物", "日付欄が欠落")],
        "golden": [_record(None, "朝食", "里芋の煮物", "日付欄が欠落", review=True, reason="対象日不足")],
    },
]


def _draw_fixture(spec):
    image = Image.new("RGB", PAGE_SIZE, "white")
    draw = ImageDraw.Draw(image)
    title_font = _font(42)
    header_font = _font(28)
    cell_font = _font(31)
    note_font = _font(24)
    overlays = []

    def text(x, y, value, font, *, fill=(32, 43, 55)):
        value = str(value)
        draw.text((x, y), value, font=font, fill=fill)
        if value.strip():
            overlays.append((x, y, value, 14))

    text(62, 42, "献立表　2026年12月　架空施設 給食サンプル", title_font)
    text(64, 112, f"資料番号 {spec['id']}　対象年月 {TARGET_MONTH}", note_font, fill=(75, 85, 95))
    x0, y0 = 52, 200
    widths = [220, 170, 570, 320]
    heads = ["対象日", "食事区分", "料理名・内容", "備考"]
    row_height = 145
    header_height = 75
    x_positions = [x0]
    for width in widths:
        x_positions.append(x_positions[-1] + width)

    if spec["layout"] == "merged":
        draw.rectangle((x0, y0, x_positions[-1], y0 + header_height + row_height * 2), outline=(45, 55, 65), width=3)
        draw.rectangle((x0, y0, x_positions[-1], y0 + header_height), fill=(232, 238, 243), outline=(45, 55, 65), width=2)
        text(x0 + 15, y0 + 17, "日付", header_font)
        text(x_positions[1] + 14, y0 + 17, "区分", header_font)
        text(x_positions[2] + 15, y0 + 17, "献立", header_font)
        text(x_positions[3] + 15, y0 + 17, "昼夕共通の汁物", header_font)
        merged_y = y0 + header_height
        draw.line((x0, merged_y + row_height, x_positions[3], merged_y + row_height), fill=(45, 55, 65), width=2)
        draw.line((x_positions[3], merged_y, x_positions[3], merged_y + row_height * 2), fill=(45, 55, 65), width=2)
        draw.line((x0, merged_y, x0, merged_y + row_height * 2), fill=(45, 55, 65), width=2)
        draw.line((x_positions[1], merged_y, x_positions[1], merged_y + row_height * 2), fill=(45, 55, 65), width=2)
        draw.line((x_positions[2], merged_y, x_positions[2], merged_y + row_height * 2), fill=(45, 55, 65), width=2)
        draw.line((x_positions[3], merged_y, x_positions[3], merged_y + row_height * 2), fill=(45, 55, 65), width=2)
        for index, row in enumerate(spec["visible_rows"]):
            y = merged_y + index * row_height
            text(x0 + 12, y + 45, row[0], cell_font)
            text(x_positions[1] + 12, y + 45, row[1], cell_font)
            text(x_positions[2] + 12, y + 45, row[2], cell_font)
        text(x_positions[3] + 18, merged_y + 112, "昼夕共通：すまし汁", cell_font)
        return image, overlays

    # Standard table with a date, category, menu, and notes column.
    for col, label in enumerate(heads):
        x = x_positions[col]
        draw.rectangle((x, y0, x_positions[col + 1], y0 + header_height), fill=(232, 238, 243), outline=(45, 55, 65), width=2)
        text(x + 10, y0 + 18, label, header_font)
    for row_index, row in enumerate(spec["visible_rows"]):
        y = y0 + header_height + row_index * row_height
        for col in range(len(widths)):
            draw.rectangle((x_positions[col], y, x_positions[col + 1], y + row_height), outline=(70, 80, 90), width=2)
        day, meal, dish, note = row
        if spec["layout"] == "missing_date":
            day = "（空欄）"
        text(x0 + 10, y + 42, day or "", cell_font)
        text(x_positions[1] + 10, y + 42, meal, cell_font)
        text(x_positions[2] + 10, y + 42, dish, cell_font)
        text(x_positions[3] + 10, y + 44, note, note_font)
    footer_y = y0 + header_height + len(spec["visible_rows"]) * row_height + 38
    text(x0 + 5, footer_y, "本資料は評価用に作成した架空データです。", note_font, fill=(95, 95, 95))

    if spec["layout"] == "vertical":
        vertical = "注意：だしは別添え"
        vx = 1315
        for index, char in enumerate(vertical):
            draw.text((vx, 270 + index * 34), char, font=note_font, fill=(45, 55, 65))
        overlays.append((vx, 270, vertical, 12))

    if spec["render"] in ("unreadable", "low_resolution"):
        image = image.resize((260, 190), Image.Resampling.BILINEAR)
        image = image.resize(PAGE_SIZE, Image.Resampling.BILINEAR)
        image = image.filter(ImageFilter.GaussianBlur(4.2 if spec["render"] == "unreadable" else 2.2))
        # Do not add a text layer for intentionally unreadable material.
        overlays = []
    elif spec["render"] == "scan":
        image = image.rotate(1.1, resample=Image.Resampling.BICUBIC, fillcolor=(238, 237, 230), expand=False)
        pixels = image.load()
        rng = random.Random(spec["id"])
        for _ in range(18000):
            x = rng.randrange(PAGE_SIZE[0])
            y = rng.randrange(PAGE_SIZE[1])
            old = pixels[x, y]
            delta = rng.randrange(-8, 9)
            pixels[x, y] = tuple(max(0, min(255, channel + delta)) for channel in old)
        image = image.filter(ImageFilter.GaussianBlur(0.25))
        overlays = []
    elif spec["render"] == "photo":
        image = image.rotate(-1.6, resample=Image.Resampling.BICUBIC, fillcolor=(239, 237, 231), expand=False)

    return image, overlays


def _make_pdf(image: Image.Image, overlays):
    """Build a one-page JPEG-backed PDF with invisible Japanese text for typed sheets."""
    jpeg_buffer = BytesIO()
    image.convert("RGB").save(jpeg_buffer, format="JPEG", quality=93, optimize=True)
    jpeg = jpeg_buffer.getvalue()
    width, height = image.size
    scale = 0.5  # 144 dpi raster page -> PDF points at 72 dpi.
    page_w, page_h = width * scale, height * scale
    commands = [f"q {page_w:.2f} 0 0 {page_h:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii")]
    if overlays:
        commands.append(b"BT /F1 10 Tf 3 Tr\n")
        for x, y, value, font_size in overlays:
            glyphs = ("\ufeff" + value).encode("utf-16-be").hex().upper()
            pdf_x = x * scale
            pdf_y = page_h - y * scale - font_size * scale
            commands.append(f"1 0 0 1 {pdf_x:.2f} {pdf_y:.2f} Tm <{glyphs}> Tj\n".encode("ascii"))
        commands.append(b"ET\n")
    content = b"".join(commands)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w:.2f} {page_h:.2f}] "
            "/Resources << /XObject << /Im0 4 0 R >> /Font << /F1 5 0 R >> >> /Contents 7 0 R >>"
        ).encode("ascii"),
        (
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg)} >>\nstream\n"
        ).encode("ascii") + jpeg + b"\nendstream",
        b"<< /Type /Font /Subtype /Type0 /BaseFont /HeiseiMin-W3 /Encoding /UniJIS-UTF16-H /DescendantFonts [6 0 R] >>",
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HeiseiMin-W3 /CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 7 >> /DW 1000 >>",
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream",
    ]
    parts = [b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(sum(len(part) for part in parts))
        parts.extend((f"{index} 0 obj\n".encode("ascii"), obj, b"\nendobj\n"))
    xref_offset = sum(len(part) for part in parts)
    parts.append(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        parts.append(f"{offset:010d} 00000 n \n".encode("ascii"))
    parts.append(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return b"".join(parts)


def _validate_definition(spec):
    if not re.fullmatch(r"MM-AI-\d{2}", spec["id"]):
        raise ValueError(f"Invalid fixed fixture ID: {spec['id']}")
    if spec["format"] not in ("pdf", "jpeg", "png"):
        raise ValueError(f"Unsupported fixture format: {spec['format']}")
    if len(spec["visible_rows"]) != len(spec["golden"]):
        raise ValueError(f"Visible/golden row count differs: {spec['id']}")
    for row in spec["golden"]:
        if row["meal_type"] not in MEAL_TYPES:
            raise ValueError(f"Invalid meal type in {spec['id']}")
        if row["target_date"] is None and not row["needs_review"]:
            raise ValueError(f"Unknown date must require review: {spec['id']}")
        if (row["menu_content"] is None or row["notes"] is None) and not row["needs_review"]:
            raise ValueError(f"Unknown field must require review: {spec['id']}")


def generate():
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {
        "target_month": TARGET_MONTH,
        "prompt_version": "meal-menu-ai-v1",
        "schema_version": "meal-menu-ai-output-v1",
        "fixture_count": len(FIXTURES),
        "fixtures": [],
    }
    golden = {"target_month": TARGET_MONTH, "fixtures": {}}
    for spec in FIXTURES:
        _validate_definition(spec)
        image, overlays = _draw_fixture(spec)
        path = FIXTURE_DIR / spec["filename"]
        if spec["format"] == "pdf":
            path.write_bytes(_make_pdf(image, overlays if spec["render"] == "print" else []))
        elif spec["format"] == "jpeg":
            image.save(path, format="JPEG", quality=92, optimize=True, progressive=False, subsampling=0)
        else:
            image.save(path, format="PNG", optimize=False, compress_level=6)
        if path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError(f"Fixture exceeds 20MB: {spec['id']}")
        pages = 1 if spec["format"] == "pdf" else None
        manifest["fixtures"].append({
            "id": spec["id"],
            "filename": spec["filename"],
            "format": spec["format"],
            "category": spec["category"],
            "difficulty": spec["difficulty"],
            "page_count": pages,
            "size_bytes": path.stat().st_size,
            "target_month": TARGET_MONTH,
        })
        golden["fixtures"][spec["id"]] = {"records": spec["golden"]}
    counts = {}
    for item in manifest["fixtures"]:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    manifest["category_counts"] = counts
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    GOLDEN_PATH.write_text(json.dumps(golden, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    if len(manifest["fixtures"]) != 12 or len(golden["fixtures"]) != 12:
        raise ValueError("Expected exactly 12 manifest and golden fixtures.")
    ids = {fixture["id"] for fixture in manifest["fixtures"]}
    if ids != set(golden["fixtures"]):
        raise ValueError("Manifest/golden fixture IDs differ.")
    for fixture in manifest["fixtures"]:
        path = FIXTURE_DIR / fixture["filename"]
        if not path.is_file() or path.stat().st_size != fixture["size_bytes"]:
            raise ValueError(f"Missing or changed fixture bytes: {fixture['id']}")
        if path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError(f"Fixture exceeds 20MB: {fixture['id']}")
        if fixture["format"] == "pdf":
            data = path.read_bytes()
            page_count = len(re.findall(rb"/Type\s*/Page(?!s)\b", data))
            if page_count != 1 or page_count > 10 or not data.endswith(b"%%EOF\n"):
                raise ValueError(f"PDF page count or structure invalid: {fixture['id']}")
        elif fixture["format"] == "jpeg":
            with Image.open(path) as image:
                if image.format != "JPEG":
                    raise ValueError(f"Invalid JPEG: {fixture['id']}")
                image.verify()
        elif fixture["format"] == "png":
            with Image.open(path) as image:
                if image.format != "PNG":
                    raise ValueError(f"Invalid PNG: {fixture['id']}")
                image.verify()
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true", help="Validate the existing fixed fixture files without regenerating them.")
    args = parser.parse_args()
    manifest = verify() if args.verify_only else generate()
    print(json.dumps({
        "fixture_count": manifest["fixture_count"],
        "category_counts": manifest["category_counts"],
        "total_bytes": sum(item["size_bytes"] for item in manifest["fixtures"]),
        "pages_max": max(item["page_count"] or 0 for item in manifest["fixtures"]),
        "verified": True,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
