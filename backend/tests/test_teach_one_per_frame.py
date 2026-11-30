"""Two faces in one picture are two different people (teach._one_per_frame)."""

from mediamind.core.faces import classify as clf
from mediamind.core.faces.teach import _one_per_frame


def _row(file_id, frame_no):
    return {"file_id": file_id, "frame_no": frame_no}


def test_only_the_closest_face_of_a_frame_is_filed_under_a_person():
    rows = [_row(1, 0), _row(1, 0), _row(1, 1), _row(2, 0)]
    verdicts = [
        clf.Verdict("ana", 0.50, 0.1, clf.AUTO),
        clf.Verdict("ana", 0.60, 0.1, clf.AUTO),   # same frame, closer: keeps the match
        clf.Verdict("ana", 0.45, 0.1, clf.AUTO),   # another frame of the same file: untouched
        clf.Verdict("ana", 0.44, 0.1, clf.AUTO),   # another file: untouched
    ]
    out = _one_per_frame(rows, verdicts)
    assert [v.decision for v in out] == [clf.PENDING, clf.AUTO, clf.AUTO, clf.AUTO]
    assert out[0].person == "ana"  # still asked about, never dropped


def test_different_people_in_one_frame_are_both_filed():
    rows = [_row(1, 0), _row(1, 0)]
    verdicts = [clf.Verdict("ana", 0.5, 0.1, clf.AUTO), clf.Verdict("ben", 0.5, 0.1, clf.AUTO)]
    assert [v.decision for v in _one_per_frame(rows, verdicts)] == [clf.AUTO, clf.AUTO]
