"""English phrase bank. Slots refer only to facts already chosen by the planner."""

from .language import _with_side, turn_locator, turn_timing
from .natural import plural_reference

STYLES = ("concise", "natural", "grounded")

# One final cue, one stop, no intermediate guidance on the return leg.
_RETURNS = (
    ("Turn around, retrace your steps and stop where you started.",
     "Turn back the way you came and stop at the start.",
     "Retrace your steps and stop at your starting point.",
     "Turn around and follow the same route back to the start, then stop.",
     "Go back the way you came and stop where you began.",
     "Head back along the same route and stop at the starting point."),
    ("From here, turn around and go back the way you came, stopping where you started.",
     "Now retrace your steps all the way back and stop where you began.",
     "Turn around here, follow your route back and stop at your starting point.",
     "Make your way back along the route you just took and stop where you started.",
     "Go back exactly the way you came, then stop when you reach your starting point.",
     "Turn around and retrace your steps until you're back where you began, then stop."),
    ("Follow the same route in reverse and stop at the spot where you started.",
     "Turn around and retrace the entire route, stopping at your original starting point.",
     "Follow your path back in reverse and stop exactly where you started.",
     "Return along your original path and stop at the point where you set out.",
     "Head back along the very same path and stop once you reach the starting point.",
     "Reverse your route from here and stop when you get back to where you began."),
)

# Each row is one family, with separate alternatives for the three styles.
_BANK = {
    "SIDE_ROAD": (
        ("Go straight past the side road on your {side_road}.",
         "Keep straight past the path on your {side_road}.",
         "Continue straight past the {side_road} branch."),
        ("Stay on this road as a path branches off to your {side_road}.",
         "When you see a side road on your {side_road}, keep going straight.",
         "Carry on straight past the path on your {side_road}.",
         "Keep going straight as you pass the turn on your {side_road}."),
        ("Ignore the side road on your {side_road} and keep straight.",
         "Stay on the road straight ahead, passing the branch on your {side_road}.",
         "Keep straight without turning onto the path on your {side_road}.",
         "Where the road branches to your {side_road}, stay on the straight path.")),
    "KEEP_STRAIGHT": (
        ("Keep straight at the side road.", "Go straight past the branch."),
        ("Stay on this road when you reach the side road.", "Carry straight on past the side road."),
        ("Pass the side road without turning.", "Ignore the branch and stay on the straight road.")),
    "STRAIGHT_ROAD": (
        ("Go straight ahead.", "Continue straight."),
        ("Keep going straight along this road.", "Stay on this road and keep going straight."),
        ("Follow the road straight ahead.", "Stay on the stretch of road ahead of you.")),
    "JUNCTION_STRAIGHT": (
        ("Go straight through {junction_ref}.", "Keep straight at {junction_ref}.",
         "Continue straight across {junction_ref}."),
        ("When you reach {junction_ref}, keep going straight.",
         "Walk straight on through {junction_ref}.",
         "Keep going straight as you cross {junction_ref}."),
        ("At {junction_ref}, take the road straight ahead.",
         "Go through {junction_ref} without turning.",
         "Stay on the same road straight through {junction_ref}.")),
    "JUNCTION_TURN": (
        ("Turn {direction} at {junction_ref}.", "At {junction_ref}, turn {direction}."),
        ("When you reach {junction_ref}, turn {direction}.",
         "Go to {junction_ref} and take a {direction}.",
         "Make a {direction} turn at {junction_ref}."),
        ("Follow this road to {junction_ref}, then turn {direction}.",
         "At {junction_ref}, make a {direction} turn.",
         "Take a {direction} when you get to {junction_ref}.")),
    "PAST_LANDMARK": (
        ("Go straight past {landmark_ref}.", "Keep straight past {landmark_ref}."),
        ("As you pass {landmark_ref}, keep going straight.",
         "Carry on straight past {landmark_ref}.",
         "Stay on this road and go straight past {landmark_ref}."),
        ("Look for {landmark_ref} and continue straight past {pronoun}.",
         "Walk past {landmark_ref} without turning.",
         "Keep going straight as you go by {landmark_ref}.")),
    "NEAREST_ROAD": (
        ("Take the road closest to {landmark_ref}.", "Choose the road nearest to {landmark_ref}."),
        ("When you reach the junction, take the road that passes closest to {landmark_ref}.",
         "Follow the road that runs nearest to {landmark_ref}.",
         "Take the road that brings you closest to {landmark_ref}."),
        ("At the junction, choose the road that comes closest to {landmark_ref}.",
         "Of the roads at the junction, take the one nearest to {landmark_ref}.",
         "Compare the roads at the junction and take the one closest to {landmark_ref}.")),
    "NEAREST_TURN": (
        ("Turn onto the road closest to {landmark_ref}.", "Turn onto the road nearest to {landmark_ref}."),
        ("At the junction, turn onto the road that passes nearest to {landmark_ref}.",
         "Turn onto whichever road runs closest to {landmark_ref}.",
         "When you reach the junction, turn onto the road nearest to {landmark_ref}."),
        ("Ignore the road straight ahead and turn onto the road closest to {landmark_ref}.",
         "Choose between the turns at the junction and take the road nearest to {landmark_ref}.",
         "Leave the road you're on and turn onto the road nearest to {landmark_ref}.")),
    "SPUR_PATH": (
        ("Turn {direction} onto the short path.", "Take a {direction} onto the short path."),
        ("When you reach the short path, turn {direction} onto it.",
         "Make a {direction} turn onto the short path."),
        ("Look for the short path and turn {direction} onto it.",
         "Turn {direction} off this road onto the short path.")),
    "SPUR_TURN": (
        ("Turn {direction} onto the short path to {landmark_ref}.",
         "Take a {direction} onto the short path to {landmark_ref}."),
        ("Turn {direction} onto the short path that leads to {landmark_ref}.",
         "Make a {direction} turn onto the path to {landmark_ref}."),
        ("Look for the short path to {landmark_ref} and turn {direction} onto it.",
         "Turn {direction} off this road onto the short path leading to {landmark_ref}.")),
    "WAYPOINT": (
        ("Go to {goal_ref}.", "Continue to {goal_ref}.", "Walk up to {goal_ref}."),
        ("Keep going until you reach {goal_ref}.", "Make your way to {goal_ref}.",
         "Carry on until you get to {goal_ref}."),
        ("Follow this path all the way to {goal_ref}.", "Go as far as {goal_ref}.",
         "Follow the road until you reach {goal_ref}.")),
    "ARRIVE_AT": (
        ("Stop at {goal_ref}.", "Go to {goal_ref} and stop."),
        ("Keep going until you get to {goal_ref}, then stop.",
         "Walk to {goal_ref} and stop there.",
         "Come to a stop when you reach {goal_ref}."),
        ("Follow the path to {goal_ref} and stop there.",
         "Stop when you reach {goal_ref}.",
         "Continue as far as {goal_ref} and stop at that point.")),
    "ARRIVE_IN_FRONT": (
        ("Stop in front of {goal_ref}.", "Stop just in front of {goal_ref}."),
        ("Go up to {goal_ref} and stop right in front of it.",
         "When you reach {goal_ref}, stop directly in front of it."),
        ("Come to a stop directly in front of {goal_ref}.",
         "Walk up to {goal_ref} and stop directly in front of it.")),
}

def _cap(text):
    return text[:1].upper() + text[1:]


def _lower(text):
    return text[:1].lower() + text[1:]


def pronoun(ref):
    noun = ref.rsplit(" on your ", 1)[0]
    # A bare cactus or a bus is singular even though the name ends in s.
    if noun.endswith((" cactus", " bus", " oasis", " compass", " octopus")):
        return "it"
    return "them" if plural_reference(noun) else "it"


def count_context(text, style, evidence):
    """The first match may precede this subtitle. Never enumerate those matches."""
    if style != 2 or not evidence.get("building_ordinal"):
        return text
    if text.startswith(("Look for ", "Watch for ", "Walk past ")):
        return "Counting from the start of this straight stretch, " + _lower(text)
    return "Count from the start of this straight stretch. " + text


def turn_forms(direction, facts, style, evidence):
    """All permitted TURN_BY choices use only the landmark, its side and the turn."""
    ref = facts["building_ref"]
    if not facts.get("turn_relation"):
        ref = _with_side(ref, facts.get("side"))
    locator = turn_locator(ref, facts)
    verb = f"turn {direction}"
    if style == 0:
        return (f"Turn {direction} {locator}.", f"Take a {direction} {locator}.")
    if style == 1:
        return (f"{_cap(locator)}, {verb}.", f"Make a {direction} turn {locator}.")
    side = _with_side(ref, facts.get("turn_side"))
    when = turn_timing(facts, contracted=True)
    choices = (f"Look for {side} and {verb} {when} {pronoun(ref)}.",
               f"Watch for {side}. Turn {direction} {when} {pronoun(ref)}.",
               f"{_cap(locator)}, make a {direction} turn.")
    return tuple(count_context(text, style, evidence) for text in choices)


def _bend(group, s, style, fork):
    d = s["direction"]
    if group == "BEND":
        commands = (f"Follow the bend to the {d}.", f"Follow the road as it bends {d}.",
                    f"Follow the road around the {d} bend.")
    elif fork:
        commands = (f"Bear {d} at the fork.", f"At the fork, turn slightly {d}.",
                    f"Where the road splits in a Y, bear {d}.")
    elif group == "DIAGONAL_ENTER":
        commands = (f"Bear {d} onto the diagonal road.",
                    f"Turn slightly {d} onto the diagonal road.",
                    f"Bear {d} to follow the road running diagonally.")
    else:
        commands = (f"Bear {d} at the end of the diagonal road.",
                    f"Turn slightly {d} as the diagonal road ends.",
                    f"At the end of the diagonal stretch, bear {d}.")
    locator = s.get("locator") or s.get("nearby", "").strip()
    command = commands[style]
    if locator:
        if group == "DIAGONAL_EXIT" and not fork:
            command = (f"At the end of the diagonal road, bear {d} {_lower(locator)}.",
                       f"Turn slightly {d} {_lower(locator)} as the diagonal road ends.",
                       f"At the end of the diagonal stretch, bear {d} {_lower(locator)}.")[style]
        elif fork:
            command = f"{_cap(locator)}, bear {d} at the fork."
        else:
            command = _cap(locator) + ", " + _lower(command)
    return (command,)


def forms(group, slots, style, target, source, *, early_count=False):
    if group == "RETURN_TO_START":
        return _RETURNS[style]
    if group == "NEAREST_ROAD":
        data = target["metadata"]["road_relation"]
        if "excluded_straight_segment_id" in data:
            group = "NEAREST_TURN"
    if group == "TURN_BY":
        return turn_forms(target["slots"]["direction"], source["slots"], style,
                          {} if early_count else source["metadata"])
    if group in ("BEND", "DIAGONAL_ENTER", "DIAGONAL_EXIT"):
        return _bend(group, slots, style, target["metadata"].get("fork"))
    if group == "PAST_LANDMARK":
        slots = dict(slots, pronoun=pronoun(slots["landmark_ref"]))
    if group not in _BANK:
        return ()
    return tuple(t.format(**slots) for t in _BANK[group][style])


def bridge_command(style):
    return ("Cross the bridge. ", "Go over the bridge. ",
            "Follow this road across the bridge. ")[style]


def bridge_approach(text, ref, style, at, deck):
    """Mention an approach landmark exactly once, at its position along the path."""
    if at <= deck[0]:
        lead = (f"Pass {ref}, then cross the bridge.",
                f"Go past {ref} and cross the bridge.",
                f"Pass {ref} and follow this road across the bridge.")[style]
    elif at >= deck[1]:
        lead = (f"Cross the bridge, then pass {ref}.",
                f"Go over the bridge and pass {ref}.",
                f"Follow this road across the bridge and past {ref}.")[style]
    else:
        lead = f"As you cross the bridge, go past {ref}."
    return lead + " " + text


def approach(text, ref, style):
    """Compose in travel order. Obstacles instead use the shared action renderer."""
    if style == 0 and " and " not in text and not text.startswith(("When ", "At ", "As ", "Just ")):
        return f"Pass {ref} and {_lower(text)}"
    if style == 1 and "," not in text and " and " not in text:
        return f"After you pass {ref}, {_lower(text)}"
    if style == 2 and "," not in text:
        return f"Go past {ref}, then {_lower(text)}"
    return f"Pass {ref}. {text}"
