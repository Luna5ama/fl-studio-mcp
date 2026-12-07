"""Compile and verify an organization plan against an ordered FL inventory."""
from copy import deepcopy

KINDS = ("channels", "patterns", "playlist", "mixer")


def with_ids(state):
    state = deepcopy(state)
    for kind in KINDS:
        for row in state.get(kind, ()):
            row["id"] = f'{state["revision"]}:{kind}:{row["index"]}'
    return state


def _position_name(kind, name, previous, current):
    prefix = {"mixer": "Insert ", "playlist": "Track ", "patterns": "Pattern "}.get(kind)
    if prefix and name == f"{prefix}{previous}":
        return f"{prefix}{current}"
    return name


def _move(state, kind, source, destination):
    rows = state[kind]
    first = next(i for i, row in enumerate(rows) if row["index"] == min(source, destination))
    last = next(i for i, row in enumerate(rows) if row["index"] == max(source, destination))
    segment = rows[first:last + 1]
    indices = [row["index"] for row in segment]
    segment = segment[-1:] + segment[:-1] if source > destination else segment[1:] + segment[:1]
    renumber = {row["index"]: index for row, index in zip(segment, indices)}
    rows[first:last + 1] = segment
    for row in segment:
        previous = row["index"]
        index = renumber[previous]
        row["name"] = _position_name(kind, row["name"], previous, index)
        row["index"] = index
    if kind == "mixer":
        for row in state["channels"]:
            index = row["target_mixer"]
            row["target_mixer"] = renumber.get(index, index)
        for route in state["routes"]:
            for field in ("source_track", "destination_track"):
                index = route[field]
                route[field] = renumber.get(index, index)
        state["routes"].sort(key=lambda row: (row["source_track"], row["destination_track"]))


def action_view(state, action):
    """Project a full inventory onto the identities one action can change."""
    kind = action["kind"]
    if action["action"] == "move":
        low, high = sorted((action["source"], action["destination"]))
        indices = range(low, high + 1)
    else:
        indices = (action["index"],)
    view = {
        "project": state["project"], "session": state.get("session"),
        "rows": [
            {key: value for key, value in row.items() if key != "id"}
            for row in state[kind] if row["index"] in indices
        ],
    }
    if kind == "mixer" and action["action"] == "move":
        view["routes"] = [
            route.copy() for route in state["routes"]
            if route["source_track"] in indices or route["destination_track"] in indices
        ]
        view["channel_targets"] = [
            [row["index"], row["target_mixer"]] for row in state["channels"]
        ]
    return view


def _same_rows(left, right):
    return (
        {k: v for k, v in left.items() if k not in ("index", "id")}
        == {k: v for k, v in right.items() if k not in ("index", "id")}
    )


def differences(expected, actual):
    """Return the sections where the observed project differs from the prediction."""
    changed = []
    for kind in KINDS:
        expected_rows, observed_rows = expected[kind], actual[kind]
        if len(expected_rows) != len(observed_rows) or any(
            e["index"] != a["index"] or not _same_rows(e, a)
            for e, a in zip(expected_rows, observed_rows)
        ):
            changed.append(kind)
    if expected["routes"] != actual["routes"]:
        changed.append("routes")
    if expected["project"] != actual["project"] or expected.get("session") != actual.get("session"):
        changed.append("project")
    return changed


def _requested_edits(config, valid_ids):
    edits = config.get("edits", {})
    if not isinstance(edits, dict) or edits.keys() - valid_ids:
        raise ValueError("edits must map current inventory ids to name/color changes")
    for item_id, change in edits.items():
        if not isinstance(change, dict) or not change or change.keys() - {"name", "color"}:
            raise ValueError(f"{item_id}: specify name, color, or both")
        if "name" in change:
            name = change["name"]
            if (
                not isinstance(name, str) or not name.strip() or len(name) > 128
                or any(ord(char) < 32 for char in name)
            ):
                raise ValueError(f"{item_id}: name must contain 1–128 printable characters")
        if "color" in change and (
            type(change["color"]) is not int or not 0 <= change["color"] <= 0xFFFFFF
        ):
            raise ValueError(f"{item_id}: color must be a 24-bit FL packed color integer")
    return edits


def _desired_order(config, current):
    order = config.get("order")
    if "order" not in config:
        return current
    if (
        not isinstance(order, list) or not all(isinstance(item, str) for item in order)
        or len(order) != len(set(order)) or not set(order) <= set(current)
    ):
        raise ValueError("order must list distinct current inventory ids")
    # A partial permutation assigns the listed rows to their original slots.
    reorder = set(order)
    remaining = iter(order)
    return [next(remaining) if item in reorder else item for item in current]


def _intervals(current, desired, reverse=False):
    order = current.copy()
    targets = range(len(order) - 1, -1, -1) if reverse else range(len(order))
    moves = []
    for target in targets:
        item = desired[target]
        source = order.index(item)
        if source != target:
            order.insert(target, order.pop(source))
            moves.append((source, target, item))
    return moves


def compile_plan(inventory, plan):
    if not isinstance(plan, dict) or plan.keys() - {"revision", *KINDS}:
        raise ValueError("Use a revision and organization sections from the inventory")
    if inventory["revision"] != plan.get("revision"):
        raise ValueError("Inventory revision changed. Read the inventory and rebuild the plan.")
    expected = deepcopy(inventory)
    # Actions capture stable keys. The executor resolves indices after each verified move.
    actions = []
    for kind in KINDS:
        config = plan.get(kind, {})
        if not isinstance(config, dict) or config.keys() - {"order", "edits"}:
            raise ValueError(f"{kind} must contain order and/or edits")
        current = [row["id"] for row in expected[kind]]
        edits = _requested_edits(config, set(current))
        desired = _desired_order(config, current)
        if desired != current:
            mechanism = inventory["reorder"].get(kind)
            if not mechanism:
                raise ValueError(f"{kind} reorder is unavailable on this host")
            if any(
                row.get("fixed") and row["id"] != item
                for row, item in zip(expected[kind], desired)
            ):
                raise ValueError(f"{kind} contains a fixed track that cannot move")
        intervals = _intervals(current, desired)
        if kind != "channels":
            intervals = min(intervals, _intervals(current, desired, True), key=len)
        for offset, target, item in intervals:
            source, destination = expected[kind][offset], expected[kind][target]
            first, last = sorted((offset, target))
            if any(row.get("fixed") for row in expected[kind][first:last + 1]):
                raise ValueError(f"{kind} cannot move across a fixed track")
            steps = last - first
            if abs(source["index"] - destination["index"]) != steps:
                raise ValueError(f"{kind} move crosses an unused slot")
            if kind == "playlist" and mechanism == "d" and (
                not source["name"]
                or sum(
                    r["name"].casefold() == source["name"].casefold() for r in expected[kind]
                ) != 1
            ):
                raise ValueError("The Playlist move source needs a unique, readable label")
            action = {
                "kind": kind, "action": "move", "id": item,
                "source": source["index"], "destination": destination["index"],
                "steps": steps, "mechanism": mechanism,
            }
            before = action_view(expected, action)
            _move(expected, kind, action["source"], action["destination"])
            if before == action_view(expected, action):
                raise ValueError(f"{kind} move is indistinguishable in FL's readback")
            actions.append(action)
        for row in expected[kind]:
            for field, value in edits.get(row["id"], {}).items():
                if row.get("fixed") == "utility":
                    raise ValueError("The Mixer Current utility track cannot be edited")
                if row[field] != value:
                    actions.append({
                        "kind": kind, "action": "set", "id": row["id"], "index": row["index"],
                        "field": field, "value": value, "mechanism": "a",
                    })
                    row[field] = value
    return actions, expected


def predict(state, action):
    result = deepcopy(state)
    kind = action["kind"]
    if action["action"] == "move":
        _move(result, kind, action["source"], action["destination"])
    else:
        row = next(row for row in result[kind] if row["index"] == action["index"])
        row[action["field"]] = action["value"]
    return result
