#!/usr/bin/env python3
"""Fail a PantherFoundation deploy when `cdk diff` shows something it must not apply unattended.

Reads the text from `cdk diff PantherFoundation --exclusively --method=template --no-color`
(a file argument, or standard input) and exits 1 when the diff
  - replaces any resource (a `replace` marker on the resource line, a property that
    "requires replacement" or "may cause replacement", or a `(replaced)` reference),
  - touches any AWS::Organizations::* resource,
  - mentions a stack other than PantherFoundation, or
  - is empty or is not a cdk diff at all (so a failed or truncated diff never passes).
Deleting and in-place updates are listed but allowed.
"""

import re
import sys

TREE = "│├└─ \t"
RESOURCE = re.compile(r"^\[([+~-])\]\s+((?:AWS|Custom)::\S+|Custom::\S+)\s*(.*)$")
STACK = re.compile(r"^Stack\s+(\S+)")
REPLACE_TEXT = re.compile(r"requires replacement|may cause replacement|\(replaced\)", re.IGNORECASE)
ORGANIZATIONS = re.compile(r"AWS::Organizations::")
EXPECTED_STACK = "PantherFoundation"


def check(text):
    """Return (problems, notes). No problems means the diff may be deployed."""
    problems, notes = [], []
    if not text.strip():
        return ["empty diff output: cdk diff did not run"], notes
    stacks = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip(TREE)
        stack = STACK.match(line)
        if stack:
            stacks.append(stack.group(1))
            if stack.group(1) != EXPECTED_STACK:
                problems.append(f"line {number}: unexpected stack {stack.group(1)}")
            continue
        if ORGANIZATIONS.search(raw):
            problems.append(f"line {number}: touches an AWS::Organizations resource: {line[:120]}")
        resource = RESOURCE.match(line)
        if resource:
            kind, rtype, rest = resource.groups()
            words = rest.split()
            if (words and words[-1] == "replace") or " may replace" in f" {rest}":
                problems.append(f"line {number}: replaces {rtype} {words[0] if words else ''}".rstrip())
            elif kind == "-":
                notes.append(f"deletes {rtype} {words[0] if words else ''}".rstrip())
            continue
        if REPLACE_TEXT.search(raw):
            problems.append(f"line {number}: replacement: {line[:120]}")
    if not stacks and "There were no differences" not in text:
        problems.append("output is not a cdk diff (no Stack header and no 'no differences' line)")
    return problems, notes


def main(argv):
    text = open(argv[1], encoding="utf-8").read() if len(argv) > 1 else sys.stdin.read()
    problems, notes = check(text)
    for note in notes:
        print(f"note: {note}")
    for problem in problems:
        print(f"BLOCKED: {problem}")
    if problems:
        print("Foundation deploy blocked: the diff replaces a resource, touches AWS Organizations, or is not a clean diff.")
        return 1
    print("Foundation diff guard passed: no replacements and no AWS::Organizations changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
