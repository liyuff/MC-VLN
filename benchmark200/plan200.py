"""Fixed 200-route protocol. Each slot gets one outbound route and one English label."""

from collections import Counter
from itertools import combinations
from random import Random

STYLES = ("plains", "desert", "taiga", "snowy")
LEVEL = {"E": "Easy", "M": "Mid", "H": "Hard"}
# Base, spatial, ordinal, static obstacle, dynamic obstacle, interaction, return.
SINGLE = {"E": (10, 6, 5, 6, 5, 6), "M": (10, 5, 6, 5, 5, 5, 5), "H": (10, 5, 5, 5, 6, 5, 5)}


def mix():
    """Include all 51 combinations before allocating the remaining Mix slots."""

    def combos(chars, n):
        return ["".join(group) for group in combinations(chars, n)]

    return {
        "E07": combos("ABCDE", 2) * 2 + "AB BC CD DE AE AC".split(),
        "M08": combos("ABCDEF", 3) + "ABC DEF ADE BCF ACF BDE ABF".split(),
        "H08": combos("ABCDEF", 4),
        "H09": combos("ABCDEF", 5) * 2,
    }


def create():
    """Build the ordered plan without consuming the caller's random state."""
    groups = {}
    for level, counts in SINGLE.items():
        for j, count in enumerate(counts):
            groups[f"{level}{j + 1:02}"] = [("", "A", "B", "C", "D", "E", "F")[j]] * count
    groups.update(mix())
    rng = Random(20261231)
    tasks = []
    elevated = Counter()
    for level in "EMH":
        styles = []
        for slot, group in sorted(groups.items()):
            if slot[0] != level:
                continue
            for j, skills in enumerate(group, 1):
                if not styles:
                    styles = list(STYLES)
                    rng.shuffle(styles)
                medium = ""
                if len(skills) > 1:
                    # Memory always requires a medium outbound leg in combinations.
                    eligible = [c for c in "ABC" if c in skills]
                    rng.shuffle(eligible)
                    eligible.sort(key=lambda c: elevated[level + c])
                    need = "EMH".index(level) - int("F" in skills)
                    assert 0 <= need <= len(eligible)
                    medium = "".join(sorted(eligible[:need])) + ("F" if "F" in skills else "")
                    elevated.update(level + c for c in medium)
                tasks.append(
                    dict(
                        id=f"{slot}-{j:02}",
                        slot=slot,
                        skills=skills,
                        medium=medium,
                        style=styles.pop(),
                        level=LEVEL[level],
                        number=len(tasks) + 1,
                    )
                )
        assert not styles
    # Give the two BCDEF requests distinct styles while preserving the quotas.
    lookup = {t["id"]: t for t in tasks}
    x, y = lookup["H09-04"], lookup["H09-06"]
    x["style"], y["style"] = y["style"], x["style"]
    # Vary the second medium skill across the two one-way five-skill requests.
    lookup["H09-07"]["medium"] = "AB"
    assert len(lookup) == len(tasks) == 200
    assert len({t["slot"] for t in tasks}) == 24
    assert Counter(t["level"] for t in tasks) == {"Easy": 64, "Mid": 68, "Hard": 68}
    assert Counter(t["level"] for t in tasks if "F" in t["skills"]) == {"Mid": 19, "Hard": 25}
    assert Counter(t["style"] for t in tasks) == dict.fromkeys(STYLES, 50)
    mixed = [t["skills"] for t in tasks if len(t["skills"]) > 1]
    assert Counter(map(len, mixed)) == {2: 26, 3: 27, 4: 15, 5: 12}
    assert len(set(mixed)) == 51
    assert Counter(t["skills"] for t in tasks if len(t["skills"]) < 2) == {
        "": 30,
        "A": 16,
        "B": 16,
        "C": 16,
        "D": 16,
        "E": 16,
        "F": 10,
    }
    return tasks
