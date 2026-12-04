from sm_typing import override

import unittest

import qcow2util
import xs_errors

MiB = 1024 * 1024


class TestQCowUtil(unittest.TestCase):
    @override
    def setUp(self):
        self.qcowutil = qcow2util.QCowUtil()

    def test_validate_and_round_aligned_size(self):
        size = self.qcowutil.validateAndRoundImageSize(4 * MiB)
        self.assertEqual(size, 4 * MiB)

    def test_validate_and_round_small_size(self):
        size = self.qcowutil.validateAndRoundImageSize(64 * 1024)
        self.assertEqual(size, 2 * MiB)

    def test_validate_and_round_decimal_gib(self):
        # 1740.8 GiB, as typed in a UI, used to be rounded to 64 KiB only
        # (1869169819648 bytes), which is not a multiple of 512 KiB.
        size = self.qcowutil.validateAndRoundImageSize(1869169767219)
        self.assertEqual(size, 1869170606080)
        self.assertEqual(size % (2 * MiB), 0)

    def test_validate_and_round_max_size(self):
        max_size = self.qcowutil.getMaxImageSize()
        self.assertEqual(self.qcowutil.validateAndRoundImageSize(max_size), max_size)
        self.assertEqual(self.qcowutil.validateAndRoundImageSize(max_size - 1), max_size)

    def test_validate_and_round_negative(self):
        with self.assertRaises(xs_errors.SROSError):
            self.qcowutil.validateAndRoundImageSize(-1)

    def test_validate_and_round_too_large(self):
        with self.assertRaises(xs_errors.SROSError):
            self.qcowutil.validateAndRoundImageSize(self.qcowutil.getMaxImageSize() + 1)
