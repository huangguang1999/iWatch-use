#!/usr/bin/env python3
"""Proves with Z3, for every screen, region, control and number of commands, what the property tests only try.

A proof is about a formula, not about the code. So each one first checks that the code still says what the formula says."""
from pathlib import Path
import re
import sys

from z3 import And, BoolVal, ForAll, Function, If, Implies, Int, BoolSort, IntSort, Not, Or, Reals, Solver, sat, unsat

ROOT = Path(__file__).resolve().parents[2]
failed = []


def code(path, *lines):
    text = re.sub(r"\s+", " ", (ROOT / path).read_text())
    for line in lines:
        if line not in text:
            failed.append(line)
            print("CHANGED  %s no longer says: %s" % (path, line))


def number(path, pattern):
    return float(re.search(pattern, (ROOT / path).read_text()).group(1))


def prove(claim, given, conclusion):
    solver = Solver()
    solver.set("timeout", 60000)
    solver.add(given)
    if solver.check() != sat:  # From a premise that can never hold, anything follows.
        failed.append(claim)
        return print("EMPTY   ", claim)
    solver.add(Not(conclusion))
    verdict = solver.check()
    print("proved  " if verdict == unsat else "FAILED  ", claim, "" if verdict == unsat else solver.model() if str(verdict) == "sat" else verdict)
    if verdict != unsat:
        failed.append(claim)


RULES, WATCH = "runner/Runner/Rules.swift", "runner/Runner/Watch.swift"

# Swiping. The screen is W x H, the region x, y, w, h; everything is a real number.
code(RULES, 'case "up": (start, end) = (box.minY + 0.8 * box.height, box.minY + 0.25 * box.height)', 'case "down": (start, end) = (box.minY + 0.3 * box.height, box.minY + 0.85 * box.height)',
     'case "left": (start, end) = (min(box.minX + 0.85 * box.width, size.width - 44), box.minX + 0.1 * box.width)', 'default: (start, end) = (max(box.minX + 0.15 * box.width, 44), box.minX + 0.9 * box.width)',
     'guard (end - start) * (["down", "right"].contains(direction) ? 1 : -1) >= 20 else', "guard CGRect(origin: .zero, size: size).contains(box) else", "vertical ? [0.5, 0.25, 0.75, 0.97] : [0.5, 0.35, 0.65, 0.24, 0.97, 0.08]")
W, H, x, y, w, h, across = Reals("W H x y w h across")
region = And(x >= 0, y >= 0, w > 0, h > 0, x + w <= W, y + h <= H, across >= 0.08, across <= 0.97)
for direction, start, end, sign in (("up", y + 0.8 * h, y + 0.25 * h, -1), ("down", y + 0.3 * h, y + 0.85 * h, 1),
                                    ("left", If(x + 0.85 * w < W - 44, x + 0.85 * w, W - 44), x + 0.1 * w, -1), ("right", If(x + 0.15 * w > 44, x + 0.15 * w, 44), x + 0.9 * w, 1)):
    vertical = direction in ("up", "down")
    taken = And(region, (end - start) * sign >= 20)
    low, high = (y, y + h) if vertical else (x, x + w)
    prove("a swipe %s stays inside its region" % direction, taken, And(low <= start, start <= high, low <= end, end <= high))
    prove("a swipe %s over the whole screen is long enough on every watch (136 x 170 pt and up)" % direction, And(x == 0, y == 0, w == W, h == H, W >= 136, H >= 170), (end - start) * sign >= 20)
    if not vertical:
        prove("a swipe %s starts 44 pt from the edge that goes back" % direction, taken, start >= 44 if sign > 0 else start <= W - 44)

# Touching an element fx, fy, fw, fh under a navigation bar that ends at bar.
code(RULES, "if visible.minY < bar, visible.maxY > bar { guard visible.maxY > bar + 6 else { return nil } visible = CGRect(x: visible.minX, y: bar, width: visible.width, height: visible.maxY - bar) }",
     "return visible.isEmpty ? nil : CGPoint(x: visible.midX, y: visible.midY)")
fx, fy, fw, fh, bar = Reals("fx fy fw fh bar")
lowest, highest = (lambda a, b: If(a < b, a, b)), (lambda a, b: If(a > b, a, b))
left, right, top, bottom = highest(fx, 0), lowest(fx + fw, W), highest(fy, 0), lowest(fy + fh, H)
under = And(top < bar, bottom > bar)
begins = If(under, bar, top)
px, py = (left + right) / 2, (begins + bottom) / 2
touched = And(W > 0, H > 0, fw > 0, fh > 0, bar >= 0, right > left, bottom > top, Implies(under, bottom > bar + 6))
prove("a touch lands on the element and on the screen", touched, And(fx <= px, px <= fx + fw, fy <= py, py <= fy + fh, 0 <= px, px <= W, 0 <= py, py <= H))
prove("a touch keeps 3 pt from the navigation bar unless the element lies in the bar", touched, Or(py >= bar + 3, bottom <= bar, top >= bar))

# The inbox, for any number of commands: `ran` holds whatever has been carried out, `last` is the latest.
code(RULES, "guard name > last else { try? FileManager.default.removeItem(at: file); continue }", "last = name return")
ran, last, name, i = Function("ran", IntSort(), BoolSort()), Int("last"), Int("name"), Int("i")
known = ForAll([i], Implies(ran(i), i <= last))
prove("no command is carried out twice", And(known, name > last), Not(ran(name)))
prove("no command is carried out after a later one", And(known, name > last), ForAll([i], Implies(ran(i), i < name)))
prove("and it stays that way after each command", And(known, name > last), ForAll([i], Implies(Or(ran(i), i == name), i <= name)))
code("server/direct_device.py", '"%020d" % time.clock_gettime_ns')
prove("numbers of 20 digits sort like the numbers themselves as long as a clock of 63 bits runs", BoolVal(True), BoolVal(2 ** 63 < 10 ** 20))

# Time. A gesture that can last longer than 3 s is refused unless it ends before the deadline; the others were measured (1.3 s).
code(WATCH, "guard Date().addingTimeInterval(seconds) < deadline else", "let p = try locate(c) try reserve(c.seconds ?? 1) fast { p.press(", "try reserve(0.02 * Double(old.count + text.count))", "if !crown { try reserve(6) }", "while Date() < turning { try reserve(0) pause(0.05)", "try reserve(seconds + 6)")
look, gesture = 1, 3
runner = number(WATCH, r"bannerTime = 0\n\s+deadline = Date\(\)\.addingTimeInterval\((\d+)\)") + look + gesture + number(WATCH, r"still = Date\(\)\.addingTimeInterval\((0\.\d+)\)") + number(WATCH, r"deadline = Date\(\)\.addingTimeInterval\((\d+)\)\n        var now = settled") + look
limit = number("server/iwatch_use.py", r"CALL_LIMIT = (\d+)")
left_over = number("server/direct_device.py", r"run\.until - (\d+)\)  #")
prove("the runner stops acting before the Mac stops listening (%.1f s, %.0f s)" % (runner, limit - left_over), BoolVal(True), BoolVal(runner < limit - left_over))
prove("and the Mac answers before clients give up after 60 s, with up to three last looks of 1 s", BoolVal(True), BoolVal(limit + 3 < 60))

# Pictures. pixel_to_point is rounded to four digits.
code("server/iwatch_use.py", 'round(screen["width"] / width, 4)')
pixel, scale, rounded = Reals("pixel scale rounded")
prove("a pixel is at most 0.05 pt away from the point it stands for", And(pixel >= 0, pixel <= 1000, rounded - scale <= 0.00005, scale - rounded <= 0.00005), And(pixel * rounded - pixel * scale <= 0.05, pixel * scale - pixel * rounded <= 0.05))

print("%d failed." % len(failed) if failed else "Everything is proved.")
sys.exit(bool(failed))
