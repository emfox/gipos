import unittest

from gipos.core.position import InvalidPosition, Position, SeqGuard


def make(**over):
    base = dict(
        frame="genshin-map",
        region="teyvat",
        x=12.345,
        y=-67.891,
        confidence=0.86,
        ts=1_794_320_971.5,
        stale=False,
        source="genshin-x11",
        origin="7f3c1a9e",
        seq=42,
    )
    base.update(over)
    return base


class PositionTest(unittest.TestCase):
    def test_roundtrip_and_rounding(self):
        pos = Position.from_dict(make())
        data = pos.to_dict()
        self.assertEqual(data["schema"], "gipos/position/1")
        self.assertEqual(data["x"], 12.35)
        self.assertEqual(data["y"], -67.89)
        self.assertEqual(data["confidence"], 0.86)
        self.assertEqual(data["region"], "teyvat")

    def test_unknown_fields_are_ignored_but_kept(self):
        pos = Position.from_dict(make(future_field={"a": 1}))
        self.assertEqual(pos.to_dict()["future_field"], {"a": 1})

    def test_confidence_required_when_fresh(self):
        with self.assertRaises(InvalidPosition):
            Position.from_dict(make(confidence=None))

    def test_stale_may_omit_confidence(self):
        pos = Position.from_dict(make(stale=True, confidence=None))
        self.assertTrue(pos.stale)
        self.assertIsNone(pos.confidence)

    def test_rejects_nan_and_inf(self):
        for bad in ("nan", "inf", "-inf"):
            with self.assertRaises(InvalidPosition):
                Position.from_dict(make(x=float(bad)))

    def test_rejects_out_of_range(self):
        with self.assertRaises(InvalidPosition):
            Position.from_dict(make(x=2e6))
        with self.assertRaises(InvalidPosition):
            Position.from_dict(make(confidence=1.5))
        with self.assertRaises(InvalidPosition):
            Position.from_dict(make(ts=0))

    def test_rejects_bad_identifiers(self):
        for field, value in (
            ("frame", "Genshin Map"),
            ("region", "teyvat:1"),
            ("source", "Bad Source"),
            ("origin", "XYZ"),
            ("seq", 0),
        ):
            with self.assertRaises(InvalidPosition, msg=field):
                Position.from_dict(make(**{field: value}))

    def test_region_allows_underscore(self):
        pos = Position.from_dict(make(region="chasm_underground"))
        self.assertEqual(pos.region, "chasm_underground")

    def test_unknown_schema_rejected(self):
        with self.assertRaises(InvalidPosition):
            Position.from_dict(make(schema="gipos/position/2"))


class SeqGuardTest(unittest.TestCase):
    def test_drops_out_of_order(self):
        guard = SeqGuard()
        pos = Position.from_dict(make(seq=5))
        self.assertTrue(guard.accept(pos))
        self.assertFalse(guard.accept(pos))
        self.assertTrue(guard.accept(Position.from_dict(make(seq=6))))

    def test_origin_reset_is_accepted(self):
        guard = SeqGuard()
        self.assertTrue(guard.accept(Position.from_dict(make(origin="aaaaaaaa", seq=100))))
        # 进程重启：seq 从 1 重新开始，不能被永久拒收
        self.assertTrue(guard.accept(Position.from_dict(make(origin="bbbbbbbb", seq=1))))

    def test_two_sources_are_independent(self):
        guard = SeqGuard()
        self.assertTrue(guard.accept(Position.from_dict(make(source="a", seq=3))))
        self.assertTrue(guard.accept(Position.from_dict(make(source="b", seq=1))))


if __name__ == "__main__":
    unittest.main()
