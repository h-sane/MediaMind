"""ADR-0007/0008 people-tree derivation — pure, no DB."""

from mediamind.store.people_tree import build_people_tree
from mediamind.store.persons import PersonSummary


def _p(id, name, folder):
    return PersonSummary(
        id=id,
        auto_label=f"person_{id}",
        name=name,
        face_count=1,
        media_count=1,
        sample_face_ids=[id],
        primary_folder_path=folder,
    )


def _find(node, path):
    if node.path == path:
        return node
    for g in node.subgroups:
        hit = _find(g, path)
        if hit:
            return hit
    return None


def test_home_group_is_parent_of_primary_location():
    root = build_people_tree([_p(1, "Nettle", "pop/bands/orbit/nettle")])
    orbit = _find(root, "pop/bands/orbit")
    assert orbit is not None
    assert [p.name for p in orbit.persons] == ["Nettle"]
    # ancestor groups exist but hold no persons directly
    assert _find(root, "pop/bands").persons == []
    assert _find(root, "pop").persons == []


def test_top_level_person_homes_at_root():
    root = build_people_tree([_p(1, "Mom", "Mom")])
    assert [p.name for p in root.persons] == ["Mom"]
    assert root.subgroups == []


def test_unnamed_persons_included():
    root = build_people_tree([_p(1, None, "pop/bands/orbit/x")])
    assert root.total_persons == 1
    orbit = _find(root, "pop/bands/orbit")
    assert orbit is not None
    assert orbit.persons[0].name is None


def test_unnamed_person_with_no_primary_folder_homes_at_root():
    root = build_people_tree([_p(1, None, None)])
    assert root.total_persons == 1
    assert root.persons[0].name is None
    assert root.subgroups == []


def test_no_primary_folder_homes_at_root():
    root = build_people_tree([_p(1, "Solo", None)])
    assert [p.name for p in root.persons] == ["Solo"]


def test_transitive_counts_and_sorting():
    root = build_people_tree([
        _p(1, "Sorrel", "pop/bands/orbit/sorrel"),
        _p(2, "Nettle", "pop/bands/orbit/nettle"),
        _p(3, "Reed", "pop/bands/aurora/reed"),
        _p(4, "Acacia", "pop/acacia"),
    ])
    assert root.total_persons == 4
    pop = _find(root, "pop")
    assert pop.total_persons == 4
    assert _find(root, "pop/bands").total_persons == 3
    # persons sorted by name within their home group
    assert [p.name for p in _find(root, "pop/bands/orbit").persons] == ["Nettle", "Sorrel"]
    # subgroups sorted by name (aurora before orbit)
    assert [g.name for g in _find(root, "pop/bands").subgroups] == ["aurora", "orbit"]
    # a person homed directly in a group with subgroups (acacia in pop)
    assert [p.name for p in pop.persons] == ["Acacia"]
