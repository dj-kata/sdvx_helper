"""First failed stationary comparison uses the actual reference, not a later frame."""
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest

from PIL import Image

from tests import test_select_collection_r66_stationary as stationary
from tools.select_collection_capture import BOXES, TITLE_BOXES
from tools.select_collection_movement import MovementTrace, _changes


class FirstStationaryFailure(unittest.TestCase):
    setup_route = stationary.StationaryArrival.setup_route
    observation = stationary.StationaryArrival.observation
    frame = stationary.StationaryArrival.frame

    @classmethod
    def setUpClass(cls):
        stationary.StationaryArrival.setUpClass()
        cls.detector = stationary.StationaryArrival.detector

    @staticmethod
    def mutate(image, part, x, y, delta):
        bx, by, *_ = BOXES[part]
        x, y = bx+x, by+y
        r, g, b = image.getpixel((x, y))
        sign = 1 if r+delta <= 255 else -1
        image.putpixel((x, y), (r+sign*delta, g, b))

    def test_first_failure_without_tracker_rejection_survives_later_frames(self):
        route, dst, identity = self.setup_route()
        logs = []
        witness = route._arrow_witness
        trace = MovementTrace(logs.append, "test", 7, witness, "RIGHT")
        trace.start()
        def feed(ob, seq, at):
            route.observe_arrival(ob, generation=1, sequence=seq, at=at,
                                  after=1.01, identity=identity)
            trace.observe(SimpleNamespace(sequence=seq, at=at), ob,
                          None, False, .001)
        feed(dst, 12, 1.22)
        self.assertIsNone(witness.static_failure_detail)
        changed = self.frame(1, 70)
        self.mutate(changed, "jacket", 45, 71, 1)
        self.mutate(changed, "difficulty", 26, 12, 1)
        feed(self.detector.observe(changed), 13, 1.35)
        detail = witness.static_failure_detail
        self.assertIsNotNone(detail)
        self.assertEqual(detail["reference"], dict(sequence=11, at=1.10, ms=100))
        self.assertEqual(detail["observed"], dict(sequence=13, at=1.35, ms=350))
        self.assertEqual(detail["changes"]["jacket"], dict(changed=1, maximum=1, box=[45,71,46,72]))
        self.assertEqual(detail["changes"]["center"], dict(changed=1, maximum=1, box=[25,51,26,52]))
        self.assertEqual(detail["changes"]["difficulty"], dict(changed=1, maximum=1, box=[26,12,27,13]))
        for name in ("levels", "title", "title_right", "left_title", "artist", "right_title"):
            self.assertEqual(detail["changes"][name], dict(changed=0, maximum=0, box=None))
        # Different subsequent cause/region must not replace first evidence.
        moved = self.observation(1, 71)
        feed(moved, 14, 1.48)
        feed(dst, 15, 1.60)
        trace.finish()
        self.assertIs(witness.static_failure_detail, detail)
        events = [json.loads(line.removeprefix("[MOVE] ")) for line in logs]
        first = next(x for x in events if x.get("sequence") == 13)
        self.assertFalse(first["rejected"])
        self.assertEqual(first["id"], 7)
        self.assertEqual(first["changes"], detail["changes"])
        self.assertEqual(events[-1]["stationary_failure_detail"], detail)

    def test_panes_separate_missing_incompatible_and_measured_zero(self):
        _, dst, _ = self.setup_route()
        a = dst.parts
        b = dict(a)
        b["title"] = a["title"].copy()
        _, box = TITLE_BOXES[1]
        x,y = box[0]+12,box[1]+8
        r,g,blue = b["title"].getpixel((x,y))
        b["title"].putpixel((x,y), ((r+7)%256,g,blue))
        b.pop("difficulty")
        b["levels"] = Image.new("RGB", (2,2))
        result = _changes(a,b)
        self.assertEqual(result["artist"]["box"], [12,8,13,9])
        self.assertEqual(result["left_title"], dict(changed=0, maximum=0, box=None))
        self.assertEqual(result["title_right"], dict(changed=0, maximum=0, box=None))
        self.assertEqual(result["difficulty"], {"incompatible": True})
        self.assertEqual(result["levels"], {"incompatible": True})

    def test_gap_and_missing_reference_image_are_not_false_zero(self):
        route, dst, identity = self.setup_route()
        w = route._arrow_witness
        route.observe_arrival(replace(dst, parts=None), generation=1, sequence=12,
                              at=1.55, after=1.01, identity=identity)
        info = w.static_failure_detail
        self.assertEqual(info["reason"], "destination_acquisition_gap")
        self.assertEqual(info["observed"]["sequence"], 12)
        self.assertTrue(all(x == {"incompatible": True} for x in info["changes"].values()))

if __name__ == "__main__":
    unittest.main()
