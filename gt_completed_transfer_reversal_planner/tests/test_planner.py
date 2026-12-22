from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged

from .common import PlannerCase


@tagged('post_install', '-at_install')
class TestPlanner(PlannerCase):
    def test_01_internal(self):
        self.assertEqual(self.plan().line_ids.candidate_qty, 10)

    def test_02_incoming(self):
        receipt = self.transfer(self.vendor, self.b, 5)
        self.assertIn('vendor', self.plan(receipt).step_ids.instruction)

    def test_03_delivery(self):
        self.assertEqual(self.plan(self.downstream()).line_ids.review_qty, 2)

    def test_04_pending(self):
        pending = self.downstream(done=False)
        with self.assertRaises(UserError):
            self.plan(pending)
        pending.action_cancel()
        with self.assertRaises(UserError):
            pending.action_plan_reversal()

    def test_05_demo(self):
        self.downstream()
        plan = self.plan()
        row = plan.line_ids
        self.assertEqual((row.completed_qty, row.candidate_qty, row.review_qty), (10, 8, 2))
        self.assertEqual(plan.step_ids.mapped('step_status'), ['candidate', 'manual_review', 'conditional'])
        self.assertEqual(plan.step_ids.mapped('proposed_qty'), [8, 2, 2])
        self.assertEqual(plan.step_ids[2].prerequisite_id, plan.step_ids[1])

    def test_06_chain(self):
        self.downstream(10, self.c)
        steps = self.plan().step_ids
        self.assertEqual(steps.mapped('step_status'), ['candidate', 'conditional'])
        self.assertEqual(steps[0].source_location_id.id, self.c.id)

    def test_07_partial(self):
        self.returned(3)
        self.assertEqual(self.plan().line_ids.candidate_qty, 7)

    def test_08_pending_return(self):
        self.returned(3)
        self.returned(2, done=False)
        row = self.plan().line_ids
        self.assertEqual((row.pending_return_qty, row.remaining_return_qty, row.candidate_qty), (2, 5, 5))

    def test_09_cancel(self):
        self.returned(3, done=False).action_cancel()
        self.assertEqual(self.plan().line_ids.candidate_qty, 10)

    def test_10_exchange(self):
        self.returned(1, self.returned(3))
        self.assertEqual(self.plan().analysis_status, 'manual_review')

    def test_11_full(self):
        self.returned(10)
        self.assertEqual(self.plan().analysis_status, 'no_action')

    def test_12_unavailable(self):
        self.transfer(self.b, self.customer, 10)
        self.assertEqual(self.plan().line_ids.candidate_qty, 0)

    def test_13_reserved(self):
        self.transfer(self.b, self.customer, 4, done=False).action_assign()
        row = self.plan().line_ids
        self.assertEqual((row.candidate_qty, row.reserved_qty_snapshot, row.blocked_qty), (6, 4, 4))

    def test_14_shared(self):
        source = self.transfer(self.a, self.c, 10, split=True)
        self.transfer(self.c, self.customer, 4, done=False).action_assign()
        rows = self.plan(source).line_ids
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(rows.mapped('candidate_qty')), 6)

    def test_15_lot(self):
        source = self.transfer(self.vendor, self.b, 6, lot=self.lot)
        other = self.lot.copy({'name': 'Second'})
        self.transfer(self.vendor, self.b, 7, lot=other)
        self.assertEqual(self.plan(source).line_ids.available_qty_snapshot, 6)

    def test_16_serial(self):
        source = self.transfer(self.vendor, self.b, 1, lot=self.sn)
        self.assertEqual(self.plan(source).step_ids.lot_id.id, self.sn.id)

    def test_17_moved_serial(self):
        source = self.transfer(self.vendor, self.b, 1, lot=self.sn)
        self.transfer(self.b, self.c, 1, lot=self.sn)
        self.assertEqual(self.plan(source).line_ids.review_qty, 1)

    def test_18_unit(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        dozen.active = True
        source = self.transfer(self.vendor, self.c, 1.25, unit=dozen)
        self.assertEqual(self.plan(source).line_ids.candidate_qty, 15)

