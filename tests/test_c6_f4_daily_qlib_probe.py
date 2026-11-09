import struct
import unittest
from scripts.research_c6_f4_daily_qlib_probe import decode_series, select_sample

class DailyQlibProbeTests(unittest.TestCase):
    def test_decode_applies_per_instrument_calendar_offset(self):
        raw=struct.pack('<f',2.0)+struct.pack('<3f',1.0,2.0,3.0)
        values,offset=decode_series(raw,6)
        self.assertEqual(offset,2)
        self.assertTrue(all(v!=v for v in values[:2]))
        self.assertEqual(values[2:5],(1.0,2.0,3.0))
        self.assertTrue(values[5]!=values[5])

    def test_decode_rejects_calendar_overflow(self):
        raw=struct.pack('<f',2.0)+struct.pack('<3f',1.0,2.0,3.0)
        with self.assertRaisesRegex(ValueError,'calendar_overflow'):
            decode_series(raw,4)

    def test_sample_is_deterministic_and_unique(self):
        active=['z','b','a','c','d']
        first=select_sample(active,3,20261102)
        self.assertEqual(first,select_sample(active,3,20261102))
        self.assertEqual(len(first),len(set(first)))

if __name__=='__main__': unittest.main()
