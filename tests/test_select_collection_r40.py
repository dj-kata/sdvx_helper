"""Generated R40 row-layout checks, with a mock key sink and virtual clock."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools import select_collection_route as route
from tools.select_collection_simulate import frame
from tests.test_select_collection_r34 import scene, strokes, title


def neighbor(target, source, offset):
    """Place independent complete row art/title and non-selected structure."""
    result = target.copy()
    result.paste(source.crop((578,884,724,972)), (578,884+offset))
    result.paste(source.crop((648,1002,1056,1044)), (648,1002+offset))
    result.paste((205,215,220), (748,960+offset,1044,1002+offset))
    return result


class RowTransitions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.detector = cap.Detector(cap.load_calibration(root/"calibration.json"))

    def observe(self, image):
        ob = self.detector.observe(image)
        self.assertEqual(ob.kind,"song",ob.reason)
        return ob

    def cases(self, both_long=False):
        a,b,c = scene(0,53),scene(1,109,long=both_long),scene(1,193)
        if both_long:
            b.paste(strokes(413,408,30,long=True).crop((0,0,408,30)),(648,1007))
        source = neighbor(neighbor(a,b,174),c,348)
        correct = neighbor(b,a,-174)
        skip = neighbor(c,b,-174)
        return tuple(map(self.observe,(source,correct,skip)))

    def run_walk(self, before, after, mode="down"):
        now=0.
        requests=[]
        presses=[]
        stored=[]
        walk=route.Walk(route.Route(mode,2),now,clock=lambda:now)
        n_after=0
        def tap(k):
            requests.append(k)
            presses.append(k)  # explicit stand-in for one successful OS press
        for seq in range(1,160):
            now=seq*.16
            if requests:
                ob=after[min(n_after,len(after)-1)]
                n_after+=1
            else:
                ob=before
            try:
                walk.frame(ob,generation=1,sequence=seq,timestamp=now,
                           save=lambda x:stored.append(x) or "saved",tap=tap)
            except route.Halt:
                break
            if walk.done:
                break
        self.assertTrue(walk.done)
        self.assertEqual(requests,presses)
        self.assertEqual(walk.duplicates,0)
        return requests,stored,walk

    def test_correct_single_row(self):
        a,b,_=self.cases()
        keys,stored,walk=self.run_walk(a,[b])
        self.assertEqual((keys,stored,walk.reason),(["DOWN"],[a,b],"count_limit"))
        self.assertEqual(walk.route.adjacency_outcome,"verified_one_row")

    def test_two_rows_skipped(self):
        a,_,c=self.cases()
        keys,stored,walk=self.run_walk(a,[c])
        self.assertEqual((keys,stored),(["DOWN"],[a]))
        self.assertEqual(walk.route.adjacency_outcome,"verified_skip")
        self.assertFalse(walk.completed)

    def test_missed_key_no_repeat(self):
        a,_,_=self.cases()
        keys,stored,walk=self.run_walk(a,[a])
        self.assertEqual((keys,stored),(["DOWN"],[a]))
        self.assertEqual(walk.route.adjacency_outcome,"no_movement")

    def test_transient_unknown_animation_does_not_commit(self):
        a,b,_=self.cases()
        unknown=cap.Observation("unknown","animation",a.geometry)
        keys,stored,walk=self.run_walk(a,[a,unknown,b])
        self.assertEqual((keys,stored,walk.reason),(["DOWN"],[a,b],"count_limit"))

    def test_folder_boundary_is_not_a_saved_song(self):
        a,_,_=self.cases()
        folder=self.detector.observe(frame(1,0,folder=True))
        self.assertEqual(folder.kind,"folder")
        keys,stored,walk=self.run_walk(a,[folder])
        self.assertEqual((keys,stored,walk.reason),(["DOWN"],[a],"folder_boundary"))
        self.assertEqual(walk.route.adjacency_outcome,"folder_boundary")

    def test_both_long_static_title_and_row_match(self):
        a,b,_=self.cases(both_long=True)
        self.assertTrue(all(cap._may_scroll(b.sig.titles[i]) for i in (0,2)))
        keys,stored,walk=self.run_walk(a,[b])
        self.assertEqual((keys,stored,walk.reason),(["DOWN"],[a,b],"count_limit"))

    def test_both_long_different_marquee_position_is_not_a_row_match(self):
        a,b,_=self.cases(both_long=True)
        # Same generated song/art/left title, but the incoming right-list
        # title is many pixels displaced relative to the witnessed next row.
        moved=scene(1,109,long=True)
        moved.paste(strokes(413,408,30,long=True).crop((14,0,422,30)),(648,1007))
        shifted=self.observe(neighbor(moved,scene(0,53),-174))
        self.assertFalse(a.adjacent_below.same_song(shifted.sig))
        keys,stored,walk=self.run_walk(a,[shifted])
        self.assertEqual((keys,stored),(["DOWN"],[a]))
        self.assertFalse(walk.completed)

    def test_both_long_skip_is_not_saved(self):
        a,b,c=self.cases(both_long=True)
        keys,stored,walk=self.run_walk(a,[c])
        self.assertEqual((keys,stored),(["DOWN"],[a]))
        self.assertFalse(walk.completed)

    def test_short_wrong_neighbor_never_counts_as_complete(self):
        a,b,_=self.cases()
        before=self.observe(neighbor(scene(0,53),scene(1,193),174))
        keys,stored,walk=self.run_walk(before,[b])
        self.assertEqual((keys,stored),(["DOWN"],[before]))
        self.assertFalse(walk.completed)


    def test_missing_row_remains_unverified(self):
        a,b = map(self.observe, (scene(0,53),scene(1,109)))
        keys,stored,walk=self.run_walk(a,[b])
        self.assertEqual((keys,stored,walk.reason),(["DOWN"],[a,b],"count_limit"))
        self.assertEqual(walk.route.adjacency_outcome,"unverified")
        self.assertEqual(walk.adjacency_warnings,1)

    def test_matching_destination_but_contradicting_above_stops(self):
        a,b,_=self.cases()
        wrong_above=self.observe(neighbor(scene(1,109),scene(0,179),-174))
        keys,stored,walk=self.run_walk(a,[wrong_above])
        self.assertEqual((keys,stored),(["DOWN"],[a]))
        self.assertEqual(walk.route.adjacency_outcome,"contradiction")
        self.assertEqual(walk.route.adjacency_detail["expected"],"match")
        self.assertEqual(walk.route.adjacency_detail["above"],"contradiction")

    def test_all_skip_does_not_send_next_horizontal_key(self):
        # Independent complete title and rows kept through four difficulties
        # and the return to NOV. The only mocked downward press jumps two.
        def chart(song,slot,seed):
            im=title(frame(song,slot),seed)
            im.paste((205,215,220),(748,960,1044,1002))
            return im
        b=chart(1,0,109)
        c=chart(1,0,193)
        charts=[self.observe(neighbor(neighbor(chart(0,i,53),b,174),c,348))
                for i in range(4)]
        skipped=self.observe(neighbor(c,b,-174))
        now=0.
        slot=0
        moved=False
        requests,presses,saved=[],[],[]
        walk=route.Walk(route.Route("all",2),now,clock=lambda:now)
        def tap(key):
            nonlocal slot,moved
            requests.append(key)
            presses.append(key)
            if key=="DOWN":
                moved=True
            else:
                slot += 1 if key=="RIGHT" else -1
        for seq in range(1,200):
            now=seq*.16
            try:
                walk.frame(skipped if moved else charts[slot],generation=1,sequence=seq,
                           timestamp=now,save=lambda o:saved.append(o) or "saved",tap=tap)
            except route.Halt:
                break
            if walk.done:
                break
        self.assertTrue(walk.done)
        self.assertEqual(requests,["RIGHT"]*3+["LEFT"]*3+["DOWN"])
        self.assertEqual(requests,presses)
        self.assertEqual(saved,charts)
        self.assertFalse(walk.completed)
        self.assertEqual(walk.route.adjacency_outcome,"verified_skip")

if __name__=="__main__":
    unittest.main()
