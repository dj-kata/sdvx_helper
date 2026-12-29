"""Route-level checks of the trusted tracking contract, no real input.

The tracking producer is independently tested at the driver entry point.
These tests only inject its evidence and verify route/row/safety handling.
"""
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tests.select_collection_test_support import IndependentDetector, generated_calibration
from tools import select_collection_route as route
from tools.select_collection_simulate import frame
from tests.select_collection_test_support import strokes
from tests.select_collection_test_support import neighbor


@dataclass(frozen=True)
class Track:
    identity: object
    continuous: bool
    ready: bool
    moving: bool = True


def moving_chart(song, slot, seed, phases=(0,0,0)):
    image=frame(song,slot)
    for (name,box),shift,index in zip(cap.TITLE_BOXES,phases,range(3),strict=True):
        x,y=cap.BOXES[name[:-4]][:2]
        l,t,r,b=box; w,h=r-l,b-t
        strip=strokes(seed+100*index,w,h,long=True)
        image.paste(strip.crop((shift,0,shift+w,h)),(x+l,y+t))
    image.paste((205,215,220),(748,960,1044,1002))
    return image


class TrackedSelection(unittest.TestCase):
    detector = IndependentDetector()

    @classmethod
    def setUpClass(cls):
        cls._generated_calibration = generated_calibration()

    def observe(self,image):
        o=self.detector.observe(image)
        self.assertEqual(o.kind,"song",o.reason)
        return o

    def frames(self,song,slot,seed,*,with_neighbor=None,above=None):
        # Distinct phases; no simultaneous unchanged sample in these windows.
        seq=[]
        for n in range(9):
            phases=(n,2*n,3*n)
            im=moving_chart(song,slot,seed,phases)
            if with_neighbor is not None:
                im=neighbor(im,with_neighbor,174)
            if above is not None:
                im=neighbor(im,above,-174)
            seq.append(self.observe(im))
        return seq

    def test_ready_track_bridges_motion_and_saves_raw_observation(self):
        observations=self.frames(0,0,34)
        saved,keys=[],[]
        walk=route.Walk(route.Route("down",1),0.,clock=lambda:now)
        for n,ob in enumerate(observations):
            now=(n+1)*.16
            walk.frame(ob,generation=1,sequence=n+1,timestamp=now,tracking=Track(1,True,n>=4),
                       save=lambda o:saved.append(o) or "saved",tap=keys.append)
            if walk.done:break
        self.assertEqual((walk.reason,keys,walk.saved,walk.duplicates),("count_limit",[],1,0))
        self.assertIs(saved[0],ob) # no synthetic composed capture

    def test_missing_ready_never_saves(self):
        observations=self.frames(0,0,34)
        saved,keys=[],[]
        walk=route.Walk(route.Route("down",1),0.,clock=lambda:now)
        for n in range(100):
            now=(n+1)*.16
            try:
                walk.frame(observations[n%len(observations)],generation=1,sequence=n+1,
                           timestamp=now,tracking=Track(1,True,False),
                           save=lambda o:saved.append(o) or "saved",tap=keys.append)
            except route.Halt:
                break
        self.assertTrue(walk.done)
        self.assertEqual((saved,keys),([],[]))

    def test_initial_track_cannot_be_replaced(self):
        observations=self.frames(0,0,34)
        for lost in (Track(2,True,True),Track(1,False,False)):
            saved,keys=[],[]
            walk=route.Walk(route.Route("down",1),0.,clock=lambda:now)
            for n,ob in enumerate(observations):
                now=(n+1)*.16
                try:
                    walk.frame(ob,generation=1,sequence=n+1,timestamp=now,
                               tracking=Track(1,True,False) if n<2 else lost,
                               save=lambda o:saved.append(o) or "saved",tap=keys.append)
                except route.Halt:break
            self.assertEqual((saved,keys),([],[]))
            self.assertTrue(walk.done)
            self.assertIn("initial selection tracking lost",walk.reason)

    def test_track_loss_after_save_never_taps(self):
        observations=self.frames(0,0,34)
        for lost in (None,Track(2,True,True),Track(1,True,False),Track(1,False,True)):
            now=0.
            saved,keys=[],[]
            walk=route.Walk(route.Route("down",2),now,clock=lambda:now)
            for n,ob in enumerate(observations):
                now=(n+1)*.16
                try:
                    walk.frame(ob,generation=1,sequence=n+1,timestamp=now,
                               tracking=lost if saved else Track(1,True,n>=4),
                               save=lambda o:saved.append(o) or "saved",tap=keys.append)
                except route.Halt:
                    break
            self.assertEqual((len(saved),keys),(1,[]))
            self.assertTrue(walk.done)

    def test_tracked_clipped_down_with_independent_row_match(self):
        a=moving_chart(0,0,34); b=moving_chart(1,0,153)
        source=self.frames(0,0,34,with_neighbor=b)
        dest=self.frames(1,0,153,above=a)
        saved,keys=[],[]
        walk=route.Walk(route.Route("down",2),0.,clock=lambda:now)
        after=0
        for n in range(100):
            now=(n+1)*.16
            index=after if keys else n
            ob=(dest if keys else source)[index%9]
            track=Track(2 if keys else 1,True,index>=4)
            after+=bool(keys)
            try:
                walk.frame(ob,generation=1,sequence=n+1,timestamp=now,tracking=track,
                           save=lambda o:saved.append(o) or "saved",tap=keys.append)
            except route.Halt:break
            if walk.done:break
        self.assertEqual((walk.reason,keys,len(saved)),("count_limit",["DOWN"],2))
        self.assertEqual(walk.route.adjacency_outcome,"verified_one_row")

    def test_all_tracked_each_slot_and_new_track_identity_required(self):
        charts=[self.frames(0,i,34) for i in range(4)]
        for reuse in (False,True):
            saved,keys=[],[]
            walk=route.Walk(route.Route("all",1),0.,clock=lambda:now)
            slot_frames=0
            for n in range(100):
                now=(n+1)*.16
                slot=len(keys)
                ob=charts[slot][slot_frames%9]
                previous=len(keys)
                try:
                    walk.frame(ob,generation=1,sequence=n+1,timestamp=now,
                               tracking=Track(1 if reuse else slot+1,True,slot_frames>=4),
                               save=lambda o:saved.append(o) or "saved",tap=keys.append)
                except route.Halt:break
                slot_frames=0 if len(keys)!=previous else slot_frames+1
                if walk.done:break
            self.assertEqual((len(saved),keys),(1,["RIGHT"]) if reuse else (4,["RIGHT"]*3))
            self.assertEqual(walk.completed,not reuse)
            if reuse:
                self.assertIn("tracking identity reused",walk.reason)


if __name__=="__main__":
    unittest.main()
