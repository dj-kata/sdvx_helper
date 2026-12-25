"""Mock receiver: diagnostic samples only new sender frames, never input."""
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools.select_collection import Sample
from tools.select_collection_capture import Detector,load_calibration
from tools.select_collection_marquee_diagnostic import diagnose,main
from tools.select_collection_simulate import frame


class Clock:
    now=0.
    def __call__(self):
        return self.now
    def sleep(self,dt):
        self.now=round(self.now+dt,6)


class Source:
    def __init__(self,clock):
        self.clock=clock
        self.i=0
        self.image=frame(0,0)
        self.last=None
    def poll(self):
        self.i+=1
        if self.i==2:
            return self.last
        if self.i==3:
            return Sample(self.image,1,2,self.clock(),False)
        if self.i==4:
            self.last=Sample(self.image,1,3,self.clock(),True)
        elif self.i==1:
            self.last=Sample(self.image,1,1,self.clock(),True)
        return self.last


class Diagnostic(TestCase):
    def test_new_only_trace_and_no_input(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            demo.calibration(root)
            detector=Detector(load_calibration(root/"calibration.json"))
            clock=Clock()
            buf=StringIO()
            source=Source(clock)
            with patch("tools.select_collection_route.Win",side_effect=AssertionError("input")):
                counts=diagnose(source,detector,buf,seconds=.12,clock=clock,sleep=clock.sleep)
            self.assertEqual(counts,{"new":2,"song":2,"cached":1,"fallback_or_stale":1})
            rows=list(map(json.loads,buf.getvalue().splitlines()))
            self.assertEqual([r["sequence"] for r in rows if "sequence" in r],[1,3])
            self.assertEqual(rows[-1]["input_requests"],0)
            self.assertEqual(rows[-1]["captures"],0)
            self.assertEqual([r["segment"] for r in rows if "sequence" in r],[1,2])
            self.assertNotIn("pixels",buf.getvalue())

    def test_existing_output_is_never_overwritten(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            cal=root/"cal"
            cal.mkdir()
            demo.calibration(cal)
            out=root/"existing"
            out.mkdir()
            marker=out/"marker"
            marker.write_text("keep")
            with patch("tools.select_collection_marquee_diagnostic.SpoutSource",
                       side_effect=AssertionError("receiver launched")):
                self.assertEqual(main(["--calibration",str(cal/"calibration.json"),
                                       "--out",str(out)]),1)
            self.assertEqual(marker.read_text(),"keep")
