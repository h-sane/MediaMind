from types import SimpleNamespace

from mediamind.core import same_person


def test_alike_names_are_asked_about_without_matching_faces():
    people = [SimpleNamespace(id=str(i), name=name, members=[]) for i, name in enumerate(
        ["Asha", "Asha Rao", "Priyanka", "Priyankaa", "Rahul Verma", "Ritu Verma"])]
    found = {(a, b) for a, b, _ in same_person.pairs(people, {}, {}, set())}
    assert found == {("0", "1"), ("2", "3")}  # one shared surname is not alike
    assert same_person.pairs(people[:2], {}, {}, {frozenset(("asha", "asha rao"))}) == []
