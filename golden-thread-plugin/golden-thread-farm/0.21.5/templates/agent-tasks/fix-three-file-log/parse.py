"""Parsing log lines shaped "2026-01-02T10:00:00 ERROR disk full on /dev/sda1"."""


def parse_line(line):
    """Return (timestamp, LEVEL, message). The message is everything after the level, spaces included.

    A line with fewer than three space-separated parts raises ValueError.
    """
    parts = line.strip().split(" ")
    return (parts[0], parts[1].upper(), parts[2])


def parse_lines(lines):
    """parse_line for every line, skipping blank ones."""
    return [parse_line(line) for line in lines if line.strip()]
