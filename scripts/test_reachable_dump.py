import tempfile
import unittest
from pathlib import Path

from latchline.reachable_dump import project_dump, require_same_records


STATE = '''State 1:
/\\ jobs = [ ingest |-> [phase |-> "ready", acked |-> FALSE, owner |-> "no-worker", epoch |-> 0, published |-> 0],
 index |-> [phase |-> "ready", acked |-> FALSE, owner |-> "no-worker", epoch |-> 0, published |-> 0]]
/\\ online = TRUE
/\\ lastJob = "no-job"
/\\ interruptedPair = FALSE
'''


class DumpTests(unittest.TestCase):
    def parse(self, source):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "states.dump"
            path.write_text(source)
            return project_dump(path)

    def test_volatile_fields_are_projected(self):
        states, records = self.parse(STATE + STATE.replace("State 1", "State 2").replace("online = TRUE", "online = FALSE"))
        self.assertEqual(len(states), 2)
        self.assertEqual(len(records), 1)

    def test_rejects_corrupt_dumps(self):
        for bad in ("", STATE.replace("State 1", "State 2"),
                    STATE + STATE.replace("State 1", "State 2"),
                    STATE.replace("epoch |-> 0", "epoch |-> FALSE"),
                    STATE.replace("epoch |-> 0", "epoch |-> 0, epoch |-> 1"),
                    STATE.replace("lastJob", "wrong"),
                    STATE.replace("online = TRUE", "online = 1"),
                    STATE + "junk", STATE[:-12]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.parse(bad)

    def test_equal_counts_are_not_equal_sets(self):
        _, records = self.parse(STATE)
        _, mutated = self.parse(STATE.replace('"ready"', '"exhausted"', 1))
        self.assertEqual(len(records), len(mutated))
        with self.assertRaisesRegex(AssertionError, "1 missing, 1 extra"):
            require_same_records(records, mutated)
        require_same_records(records, records)


if __name__ == "__main__":
    unittest.main()
