import math
from html import escape

INK = "#172642"
MUTED = "#495d78"
TEAL = "#007769"
VIOLET = "#5545b4"
GRID = "#d8e2ee"
PALE = "#f3f7fb"


class Chart:
    def __init__(self, title, subtitle, width, height):
        self.elements = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" role="img" aria-labelledby="title desc">',
            f'<title id="title">{escape(title)}</title>',
            f'<desc id="desc">{escape(subtitle)}</desc>',
            '<rect width="100%" height="100%" rx="16" fill="white"/>',
            '<g font-family="DejaVu Sans, sans-serif" fill="#172642">',
        ]
        self.label(26, 39, title, size=25, bold=True)
        self.label(26, 67, subtitle, color=MUTED, size=14)

    def label(self, x, y, text, color=INK, size=15, anchor="start", bold=False):
        self.elements.append(
            f'<text x="{x:g}" y="{y:g}" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}" font-weight="{700 if bold else 400}">{escape(text)}</text>'
        )

    def rect(self, x, y, w, h, color, radius=0):
        self.elements.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{radius}" fill="{color}"/>'
        )

    def line(self, x, y, end, bottom, color, width=1):
        self.elements.append(
            f'<path d="M{x:g} {y:g} L{end:g} {bottom:g}" stroke="{color}" stroke-width="{width}"/>'
        )

    def dot(self, x, y, color):
        self.elements.append(f'<circle cx="{x:g}" cy="{y:g}" r="5.5" fill="{color}" stroke="white"/>')

    def save(self, path):
        path.write_text("\n".join(self.elements + ["</g>", "</svg>"]) + "\n")


def throughput(path, groups, workers, table):
    ratios = [table[c.name, n, "nanio"][q] for _, cases in groups for c in cases
              for n in workers for q in ("ratio_q1", "ratio_q3")]
    low = min(-1, math.floor(math.log2(min(ratios))))
    high = max(1, math.ceil(math.log2(max(ratios))))
    span = max(266, 47 * (high - low))
    column = span + 114
    width = 278 + len(workers) * column
    height = 170 + sum(30 + 34 * len(cases) for _, cases in groups)
    chart = Chart("Throughput   /   nanio ÷ Tokio",
                  "Dots show paired medians. Lines span the middle 50% of rounds. Log scale, 1× is parity.",
                  width, height)
    chart.label(26, 106, "Higher throughput", bold=True)
    chart.dot(32, 126, VIOLET)
    chart.label(44, 131, "Tokio", VIOLET, 14, bold=True)
    chart.dot(114, 126, TEAL)
    chart.label(126, 131, "nanio", TEAL, 14, bold=True)
    positions = []
    y = 146
    for title, cases in groups:
        chart.rect(16, y, width - 32, 30, "#e7eef7", 4)
        chart.label(26, y + 20, title.upper(), MUTED, 13, bold=True)
        y += 30
        for i, case in enumerate(cases):
            if i % 2:
                chart.rect(16, y, width - 32, 34, PALE)
            chart.label(26, y + 22, NAMES[case.name])
            positions.append((case, y + 17))
            y += 34
    for i, n in enumerate(workers):
        left = 276 + i * column

        def x(value):
            return left + span * (value - low) / (high - low)

        chart.label(left + span / 2, 102, f"{n} worker{'s' if n != 1 else ''}", anchor="middle", bold=True)
        chart.label(left + column - 28, 130, "Ratio", MUTED, 13, "end")
        for tick in range(low, high + 1):
            chart.label(x(tick), 130, f"{2 ** tick:g}×", MUTED, 13, "middle", tick == 0)
            for _, cy in positions:
                chart.line(x(tick), cy - 17, x(tick), cy + 17, MUTED if tick == 0 else GRID, 1.6 if tick == 0 else 1)
        for case, cy in positions:
            row = table[case.name, n, "nanio"]
            ratio = row["ratio_median"]
            color = TEAL if ratio > 1 else VIOLET if ratio < 1 else INK
            a, b, c = [x(math.log2(row[key])) for key in ("ratio_q1", "ratio_median", "ratio_q3")]
            chart.line(x(0), cy, b, cy, "#b5dfd8" if ratio > 1 else "#d7d2f8", 7)
            chart.line(a, cy, c, cy, color, 2)
            for edge in (a, c):
                chart.line(edge, cy - 4, edge, cy + 4, color, 1.5)
            chart.dot(b, cy, color)
            chart.label(left + column - 28, cy + 5, f"{ratio:.2f}×", color, 15, "end", True)
    chart.save(path)


def costs(path, title, unit, rows):
    chart = Chart(title, f"{unit}   /   Lower is better. Bars share a scale within each row only.",
                  1038, 143 + 40 * len(rows))
    chart.label(26, 109, "Workload", bold=True)
    chart.label(302, 109, "Workers", anchor="middle", bold=True)
    for x, name, color in [(864, "nanio", TEAL), (1008, "Tokio", VIOLET)]:
        chart.label(x, 109, name, color, anchor="end", bold=True)
    for i, (case, n, a, b) in enumerate(rows):
        y = 123 + i * 40
        if i % 2 == 0:
            chart.rect(16, y, 1006, 40, PALE, 4)
        chart.label(26, y + 25, NAMES[case.name])
        chart.label(302, y + 25, str(n), MUTED, anchor="middle")
        for value, offset, x, color in [(a, 9, 864, TEAL), (b, 22, 1008, VIOLET)]:
            chart.rect(380, y + offset, 348 * value / max(a, b), 9, color, 3)
            chart.label(x, y + 25, f"{value:,.2f}", color, anchor="end", bold=True)
    chart.save(path)


NAMES = {
    "spawn": "Spawn in batches",
    "chain": "Spawn then await",
    "chain_long": "Spawn then await (long)",
    "yield": "Yield",
    "mutex": "Mutex",
    "rwlock": "RwLock (7 reads / 1 write)",
    "semaphore": "Semaphore (1–4 permits)",
    "mpsc": "MPSC send",
    "reserve": "MPSC reserve + send",
    "mpsc_work": "MPSC + 256 steps + I/O",
    "mpsc_heavy": "MPSC + 4,096 steps + I/O",
    "oneshot": "Oneshot",
    "pingpong": "MPSC round trip",
    "notify": "Notify round trip",
    "select": "Select + cancel timer",
    "join": "Join + yield",
    "timeout": "Yield with timeout",
    "read4k": "Read 4 KiB",
    "read64k": "Read 64 KiB",
    "read64k_x8": "Read 64 KiB × 8",
    "read128k_x16": "Read 128 KiB × 16",
    "write64k": "Write 64 KiB + sync",
    "sleep1": "Sleep 1 ms",
    "sleep64": "Sleep 1 ms × 64",
    "tcp64": "TCP 64 B × 1",
    "tcp64_x16": "TCP 64 B × 16",
    "tcp4k_x32": "TCP 4 KiB × 32",
    "tcp64k_x8": "TCP 64 KiB × 8",
    "parked": "Parked, empty output",
    "parked4k": "Parked, 4 KiB output",
}
