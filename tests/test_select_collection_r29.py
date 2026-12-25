"""R29 tests are synthetic; no private captures, hashes or master entries."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from src.select_addon import catalog
from tools.select_collection_capture import BOXES, Observation, Signature, crop_digest
from tools.select_collection_route import Halt, Route
from tools.select_collection_variants import VariantPolicy, _Reference, load_policy
from tools.select_propose_image import legacy_hash


@dataclass(frozen=True)
class _Signature:
    label: str
    exact_key: bytes

    def same_song(self, other):
        return self.label == other.label

    def different_song(self, other):
        return not self.same_song(other)

    def same(self, other, settling=False):
        return self == other


def _ob(slot, label, variation=0):
    parts = {}
    for name, (x, y, right, bottom) in BOXES.items():
        parts[name] = image = Image.new("RGB", (right-x, bottom-y), (24, slot*25, 0))
        canvas = ImageDraw.Draw(image)
        if name == "jacket":
            canvas.rectangle((90, 40+slot*38, 240, 140+slot*38), fill="white")
        if variation:
            canvas.rectangle((1, 1, 6, 6), fill=(variation, 0, 0))
    geometry = ((1080, 1920), (0, 0, 1080, 1920), False, 0)
    return Observation("song", "", geometry, parts, _Signature(label, crop_digest(parts)),
                       slot, (3, 6, 9, 13))


def _policy(root, sequence):
    return VariantPolicy(root, tuple(
        _Reference(sequence[i].sig.exact_key, sequence[i].geometry, sequence[i].levels)
        for i in (0, 2, 3)
    ))


class R29RouteTests(unittest.TestCase):
    def setUp(self):
        self.stills = [_ob(i, "regular" if i < 3 else "different") for i in range(4)]
        self.policy = _policy(Path("/isolated"), self.stills)

    def route(self, count=1, reverse=False, *, enabled=True):
        return Route("all", count, reverse, variant_policy=self.policy if enabled else False)

    def lower(self, route, nov=None, exh=None):
        for ob in (nov or self.stills[0], self.stills[1], exh or self.stills[2]):
            self.assertEqual(route.step(ob), (True, route.up))
            self.assertFalse(route.variant_authorized)

    def test_explicit_authorization_respects_both_directions_and_verified_visits(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                route = self.route(2, reverse)
                self.lower(route)
                self.assertEqual(route.step(self.stills[3]), (True, route.back))
                self.assertTrue(route.variant_authorized)
                self.assertEqual(route.step(self.stills[2]), (False, route.back))
                self.assertTrue(route.variant_authorized)
                self.assertEqual(route.step(self.stills[1]), (False, route.back))
                self.assertEqual(route.step(self.stills[0]), (False, "DOWN"))
                self.assertFalse(route.variant_authorized)
                self.assertEqual(route.step(replace(self.stills[0], kind="folder")), (False, None))
                self.assertEqual(route.finished_reason, "folder_boundary")

    def test_only_exact_approved_still_with_both_lower_anchors(self):
        nov, _, exh, app = self.stills
        swapped = {**app.parts, "jacket": exh.parts["jacket"]}
        changed_title = {**app.parts, "title": nov.parts["title"]}
        for start, lower, top in (
            (nov, exh, _ob(3, "different", variation=20)),
            (nov, exh, replace(app, parts=swapped)),  # exact-looking stale signature
            (nov, exh, replace(app, parts=changed_title)),
            (_ob(0, "regular", variation=20), exh, app),
            (nov, _ob(2, "regular", variation=20), app),
        ):
            with self.subTest():
                route = self.route()
                self.lower(route, start, lower)
                with self.assertRaises(Halt):
                    route.step(top)
                self.assertEqual(set(route.visited), {0, 1, 2})

    def test_disabled_jump_and_down_are_not_exception_paths(self):
        route = self.route(enabled=False)
        self.lower(route)
        with self.assertRaises(Halt):
            route.step(self.stills[3])
        route = self.route()
        route.step(self.stills[0])
        with self.assertRaisesRegex(Halt, "unexpected difficulty"):
            route.step(self.stills[3])
        down = Route("down", 2, variant_policy=self.policy)
        down.step(self.stills[0])
        with self.assertRaises(Halt):
            down.step(replace(self.stills[0], sig=_Signature("regular", b"unknown")))

    def test_strict_nonexact_reference_accepts_only_outer_variations(self):
        app = self.stills[3]
        data = {k: v.copy() for k, v in app.parts.items()}
        draw_title = ImageDraw.Draw(data["title"])
        draw_title.rectangle((20, 8, 110, 18), fill="white")
        draw_title.rectangle((20, 39, 110, 49), fill="white")
        ImageDraw.Draw(data["title_right"]).rectangle((20, 12, 110, 22), fill="white")
        observation = replace(app, parts=data, sig=Signature.make(data))
        refs = (*self.policy.references[:2],
                _Reference(observation.sig.exact_key, app.geometry, app.levels, data))
        policy = VariantPolicy(Path("/isolated"), refs)

        def change(key, bounds, color):
            payload = {**data, key: data[key].copy()}
            ImageDraw.Draw(payload[key]).rectangle(bounds, fill=color)
            return replace(observation, parts=payload, sig=Signature.make(payload))

        self.assertTrue(policy.establishes(change("jacket", (1, 1, 16, 16), "blue")))
        self.assertFalse(policy.establishes(change("jacket", (50, 325, 150, 345), "white")))  # BEST
        self.assertFalse(policy.establishes(change("difficulty", (3, 4, 20, 25), "white")))
        self.assertFalse(policy.establishes(change("title", (20, 39, 110, 49), "black")))
        self.assertFalse(policy.establishes(change("title_right", (350, 12, 400, 22), "white")))
        self.assertFalse(policy.establishes(replace(observation, geometry=(1, 2))))

    def test_reference_sha_and_official_chart_record_validated_independently(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "variants.json"
            (root / "cal.json").write_bytes(b"synthetic")
            levels = self.stills[0].levels
            titles = {"synthetic target": ["Example", "", "", *levels],
                      "different": ["Other example", "", "", *levels]}
            charts = catalog(titles)
            references = {}
            master = {"titles": titles, "jacket": {}}
            observations = iter([self.stills[i] for i in (0, 2, 3)])
            for i, slot in zip((0, 2, 3), ("nov", "exh", "APPEND"), strict=True):
                image_file = root / f"frame-{i}.png"
                Image.new("RGB", (32, 48), (i, 0, 0)).save(image_file)
                key, = (key for key, row in charts.items()
                        if row["song"] == "synthetic target" and row["slot"] == slot)
                digest = sha256(image_file.read_bytes()).hexdigest()
                references[slot] = dict(official_key=key, image=image_file.name, sha256=digest)
                jacket = int(legacy_hash(self.stills[i].parts["jacket"]), 16)
                master["jacket"][slot] = {"synthetic target": f"{jacket:016x}",
                                          "different": f"{jacket ^ ((1 << 64)-1):016x}"}
            config.write_text(json.dumps(dict(version=1, calibration="cal.json", references=references)))
            with patch("tools.select_collection_variants.load_calibration", return_value={"identity": {}}), patch(
                "tools.select_collection_variants.proposal.load_master", return_value=(master, charts, {}),
            ), patch("tools.select_collection_variants.Detector") as detector:
                detector.return_value.observe.side_effect = lambda image: next(observations)
                policy = load_policy(config)
                self.assertTrue(policy.establishes(self.stills[3]))
                old = master["jacket"]["nov"]["different"]
                master["jacket"]["nov"]["different"] = master["jacket"]["nov"]["synthetic target"]
                observations = iter(self.stills[:1])
                with self.assertRaisesRegex(ValueError, "unique official"):
                    load_policy(config)
                master["jacket"]["nov"]["different"] = old
                (root / references["nov"]["image"]).write_bytes(b"replacement")
                with self.assertRaisesRegex(ValueError, "bytes changed"):
                    load_policy(config)


if __name__ == "__main__":
    unittest.main()
