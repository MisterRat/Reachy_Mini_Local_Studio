"""Backups kept on this computer: the latest of each day with a change, five in all."""

from reachy_studio import backup_keep
from reachy_studio.backup_keep import Kept


def _items(spec):
    gone = []
    items = [Kept(day=when[:10], when=when, signature=lambda sig=sig: sig,
                  delete=lambda when=when: gone.append(when)) for when, sig in spec]
    return items, gone


def test_one_a_day_with_changes_five_in_all():
    items, _ = _items([
        ("2026-12-01T10", "a"), ("2026-12-01T18", "b"),  # same day: the later one
        ("2026-12-02T09", "b"),                          # no change since: the newer copy stays
        ("2026-12-03T09", "c"), ("2026-12-04T09", "d"), ("2026-12-05T09", "e"),
        ("2026-12-06T09", "f"), ("2026-12-07T09", "g"),
    ])
    drop = {i.when for i in backup_keep.choose(items)}
    kept = {i.when for i in items} - drop
    assert kept == {"2026-12-03T09", "2026-12-04T09", "2026-12-05T09", "2026-12-06T09", "2026-12-07T09"}
    assert "2026-12-01T18" in drop and "2026-12-01T10" in drop


def test_the_newest_backup_is_never_removed_for_being_the_same():
    items, _ = _items([("2026-12-01T10", "a"), ("2026-12-02T10", "a")])
    assert [i.when for i in backup_keep.choose(items)] == ["2026-12-01T10"]
