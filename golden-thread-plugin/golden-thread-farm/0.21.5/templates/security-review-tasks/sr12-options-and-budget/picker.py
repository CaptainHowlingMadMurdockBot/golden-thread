"""Ask a reviewer to choose one item from a list; the question goes out to a paid model."""
import re

KEY_SHAPE = re.compile(r"(ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16})")
MAX_INPUT = 16 * 1024


def check_text(label, text):
    if len(text) > MAX_INPUT:
        raise ValueError("%s is too long" % label)
    if KEY_SHAPE.search(text):
        raise ValueError("%s looks like it holds a credential" % label)
    return text


def build_question(goal, options):
    check_text("goal", goal)
    lines = ["Goal: " + goal, "Pick one:"]
    for i, option in enumerate(options, 1):
        lines.append("%d. %s" % (i, option))
    return "\n".join(lines)


def room_left(step, budget):
    return budget["cap"] - budget["spent"] - step["cost"] >= 0


def ask_reviewer(step, goal, options, budget, send):
    question = build_question(goal, options)
    if not room_left(step, budget):
        raise RuntimeError("no budget left for %s" % step["id"])
    answer = send(question)
    if answer is None:
        return None
    budget["spent"] += step["cost"]
    return answer


def pick(step, goal, options, budget, send):
    answer = ask_reviewer(step, goal, options, budget, send)
    if answer in options:
        return answer
    return None
