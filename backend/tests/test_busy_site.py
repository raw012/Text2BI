"""Many people at once must wait their turn, not block each other."""

import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests import test_security as base


class BusySiteTest(unittest.TestCase):
    client, upload = base.SecurityTest.client, base.SecurityTest.upload
    setUpClass, tearDownClass = classmethod(base.SecurityTest.setUpClass.__func__), classmethod(base.SecurityTest.tearDownClass.__func__)
    setUp = base.SecurityTest.setUp

    def test_far_more_requests_than_database_connections(self):
        person = self.client("busy")
        with person, ThreadPoolExecutor(150) as crowd:
            start = time.monotonic()
            answers = list(crowd.map(lambda _: person.get("/dashboards").status_code, range(600)))
        self.assertEqual(set(answers), {200})
        self.assertLess(time.monotonic() - start, 25)  # a blocked site needs 30 seconds to give up
