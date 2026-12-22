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
        row = self.plan(source).line_ids
        self.assertEqual(row.review_qty, 1)
        self.assertEqual(row.serial_location_id.id, self.c.id)

    def test_18_unit(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        dozen.active = True
        source = self.transfer(self.vendor, self.c, 1.25, unit=dozen)
        self.assertEqual(self.plan(source).line_ids.candidate_qty, 15)


    def test_19_branch(self):
        self.downstream(2)
        self.downstream(3, self.c)
        row = self.plan().line_ids
        self.assertEqual((row.candidate_qty, row.review_qty, row.blocked_qty), (5, 2, 3))

    def test_20_merge(self):
        other = self.transfer(self.a, self.b, 5)
        self.transfer(self.b, self.customer, 4, origins=self.original.move_ids | other.move_ids)
        self.assertIn('Merged', self.plan().line_ids.explanation)

    def test_21_double_link(self):
        ret = self.returned(2)
        self.assertIn(ret.move_ids, self.original.move_ids.move_dest_ids)
        self.assertEqual(self.plan().line_ids.previously_returned_qty, 2)

    def test_22_cycle(self):
        child = self.downstream(2, self.c)
        child.move_ids.move_dest_ids = [Command.link(self.original.move_ids.id)]
        self.assertIn('Cycle', self.plan().line_ids.explanation)

    def test_23_possible(self):
        sale = self.transfer(self.b, self.customer, 2)
        row = self.plan().line_ids
        self.assertFalse(row.related_move_ids)
        self.assertEqual(row.possible_move_ids.ids, sale.move_ids.ids)
        action = row.with_user(self.reader).action_related_transfers()
        self.assertEqual(self.env['stock.picking'].with_user(self.reader).search(action['domain']).ids, sale.ids)
        self.assertEqual((row.candidate_qty, row.review_qty, row.linked_downstream_qty), (8, 2, 0))

    def test_24_pending_link(self):
        self.downstream(done=False)
        self.assertEqual(self.plan().line_ids.blocked_qty, 2)

    def test_25_production(self):
        production = self.env['stock.location'].search([('usage', '=', 'production'),
            ('company_id', '=', self.env.company.id)], limit=1)
        self.assertTrue(production)
        self.downstream(2, production)
        self.assertEqual(self.plan().analysis_status, 'manual_review')

    def test_26_refresh_return(self):
        plan = self.plan()
        self.returned(2)
        plan.action_refresh()
        self.assertEqual((plan.analysis_revision, plan.line_ids.candidate_qty), (2, 8))

    def test_27_refresh_reserved(self):
        plan = self.plan()
        self.transfer(self.b, self.customer, 3, done=False).action_assign()
        plan.action_refresh()
        self.assertEqual(plan.line_ids.candidate_qty, 7)

    def test_28_reason(self):
        with self.assertRaises(ValidationError):
            self.Plan.create(dict(picking_id=self.original.id, reason='  '))

    def test_29_user(self):
        plan = self.plan().with_user(self.reader)
        self.assertEqual(plan.line_ids.candidate_qty, 10)
        with self.assertRaises(AccessError):
            plan.action_refresh()
        with self.assertRaises(AccessError):
            plan.create(dict(picking_id=self.original.id, reason='Create'))
        with self.assertRaises(AccessError):
            self.original.with_user(self.reader).action_plan_reversal()

    def test_30_tamper(self):
        plan = self.plan()
        for obj, vals in [(plan, {'analysis_revision': 4}), (plan.line_ids, {'candidate_qty': 99}),
                          (plan.step_ids, {'proposed_qty': 99})]:
            with self.assertRaises(AccessError):
                obj.with_context(internal=True).write(vals)
            with self.assertRaises(AccessError):
                obj.unlink()
        with self.assertRaises(AccessError):
            self.Plan.create(dict(picking_id=self.original.id, reason='Test', step_ids=[]))

    def test_31_company(self):
        plan = self.plan()
        stranger = self.manager.copy(dict(login='other.manager', company_ids=[Command.set(self.other.ids)],
                                          company_id=self.other.id))
        for obj in (plan, plan.line_ids, plan.step_ids):
            isolated = obj.with_user(stranger).with_context(allowed_company_ids=self.other.ids)
            self.assertFalse(isolated.search([('id', '=', obj.id)]))
            with self.assertRaises(AccessError):
                isolated.read(['company_id'])

    def test_32_injection(self):
        with self.assertRaises(AccessError):
            self.Plan.create(dict(company_id=self.other.id, picking_id=self.original.id, reason='Test'))
        plan = self.Plan.with_context(default_company_id=self.other.id, default_analysis_revision=10).create(
            dict(picking_id=self.original.id, reason='Test'))
        self.assertEqual((plan.company_id.id, plan.analysis_revision), (self.env.company.id, 1))

    def test_33_child(self):
        plan = self.plan()
        for child in (plan.step_ids, plan.line_ids):
            with self.assertRaises(AccessError):
                child.with_context(internal=True).create(dict(plan_id=plan.id))


    def test_34_history(self):
        source = self.original
        before = source.read(['state', 'move_ids', 'date_done', 'write_date'])
        lines = source.move_line_ids.read(['quantity', 'write_date'])
        self.plan().action_refresh()
        self.assertEqual(source.read(['state', 'move_ids', 'date_done', 'write_date']), before)
        self.assertEqual(source.move_line_ids.read(['quantity', 'write_date']), lines)

    def test_35_quant(self):
        self.transfer(self.b, self.customer, 2, done=False).action_assign()
        def balances():
            return self.env['stock.quant'].search_read([('product_id', '=', self.product.id)],
                ['quantity', 'reserved_quantity', 'write_date'], order='id')
        before = balances()
        self.plan().action_refresh()
        self.assertEqual(before, balances())

    def test_36_no_documents(self):
        def records():
            return {model: self.env[model].search_read([], ['write_date'], order='id')
                    for model in ('stock.picking', 'stock.move', 'stock.move.line',
                                  'product.value', 'stock.valuation.layer', 'stock.valuation',
                                  'account.move', 'account.move.line')
                    if model in self.env}
        before = records()
        self.plan().action_refresh()
        self.assertEqual(before, records())

    def test_37_order(self):
        self.downstream()
        plan = self.plan()
        def sequence():
            return [(s.sequence, s.source_move_id.id, s.proposed_qty, s.prerequisite_id.sequence)
                    for s in plan.step_ids]
        first = sequence()
        plan.action_refresh()
        self.assertEqual(first, sequence())
        self.assertEqual([s[0] for s in first], [1, 2, 3])

    def test_38_rollback(self):
        plan = self.plan()
        before = plan.line_ids.ids, plan.step_ids.ids
        with patch.object(type(plan.step_ids), '_generate', side_effect=UserError('Interrupted')):
            with self.assertRaises(UserError):
                plan.action_refresh()
        self.assertEqual((plan.line_ids.ids, plan.step_ids.ids), before)
        self.assertEqual(plan.analysis_revision, 1)

    def test_39_contention(self):
        plan = self.plan()
        with patch.object(type(plan), 'try_lock_for_update', return_value=self.Plan.browse()):
            with self.assertRaisesRegex(UserError, 'busy'):
                plan.action_refresh()
        self.assertEqual(plan.analysis_revision, 1)

    def test_40_views(self):
        source = self.original.with_user(self.manager)
        action = source.action_plan_reversal()
        form = Form(self.Plan.with_context(**action['context']))
        form.reason = 'Review'
        plan = form.save()
        self.assertEqual(Form(plan.with_user(self.reader)).picking_id.id, source.id)
        history = source.with_user(self.reader).action_reversal_history()
        self.assertIn(plan.id, self.Plan.search(history['domain']).ids)
        self.assertIn('action_plan_reversal', source.get_view(view_type='form')['arch'])
        for kind in ('search', 'list'):
            self.assertTrue(self.Plan.get_view(view_type=kind)['arch'])
        plan.action_archive_plan()
        with self.assertRaises(UserError):
            plan.action_refresh()

    def test_41_downstream_partial_return(self):
        child = self.downstream(6, self.c)
        self.returned(2, child)
        row = self.plan().line_ids
        self.assertEqual((row.candidate_qty, row.blocked_qty), (6, 4))

    def test_42_limit(self):
        from ..models.analysis import Analysis
        self.downstream()
        with patch.object(Analysis, 'MAX_DEPTH', 0):
            plan = self.plan()
        self.assertTrue(plan.has_manual_review)
        self.assertIn('limit', plan.analysis_summary)

    def test_43_backorder(self):
        source = self.transfer(self.a, self.c, 10, done=False)
        source.move_ids.quantity = 6
        source.move_ids.picked = True
        source.with_context(skip_backorder=True).button_validate()
        self.assertEqual(source.state, 'done')
        self.assertTrue(self.env['stock.picking'].search([('backorder_id', '=', source.id)]))
        self.assertEqual(self.plan(source).line_ids.completed_qty, 6)

    def test_44_three_legs(self):
        child = self.downstream(5, self.c)
        self.transfer(self.c, self.customer, 2, origins=child.move_ids)
        steps = self.plan().step_ids
        self.assertEqual(steps.mapped('proposed_qty'), [5, 3, 3, 2, 2, 2])
        self.assertEqual([s.prerequisite_id.sequence for s in steps], [0, 0, 2, 0, 4, 5])

    def test_45_duplicate_investigations(self):
        one, two = self.plan(), self.plan()
        self.assertNotEqual(one.id, two.id)
        self.assertEqual(one.line_ids.candidate_qty, two.line_ids.candidate_qty)

    def test_46_partial_customer_return(self):
        sale = self.downstream(4)
        self.returned(1, sale)
        row = self.plan().line_ids
        self.assertEqual((row.candidate_qty, row.review_qty), (7, 3))

    def test_47_archived_user(self):
        plan = self.plan()
        with self.assertRaises(AccessError):
            plan.with_user(self.reader).action_archive_plan()
        plan.action_archive_plan()
        self.assertEqual(plan.state, 'archived')

    def test_48_cancelled_link(self):
        self.downstream(done=False).action_cancel()
        row = self.plan().line_ids
        self.assertEqual(row.candidate_qty, 10)
        self.assertFalse(row.related_move_ids)

    def test_49_exchange_net(self):
        first = self.returned(4)
        second = self.returned(2, first)
        self.assertEqual(self.plan().line_ids.previously_returned_qty, 2)
        self.returned(1, second)
        row = self.plan().line_ids
        self.assertEqual((row.previously_returned_qty, row.review_qty), (3, 7))

    def test_50_multiple_returns(self):
        self.returned(1)
        self.returned(2)
        pending = self.returned(2, done=False)
        plan = self.plan()
        row = plan.line_ids
        self.assertEqual((row.physical_remaining_qty, row.remaining_return_qty, row.candidate_qty), (7, 5, 5))
        pending.action_cancel()
        plan.action_refresh()
        self.assertEqual(plan.line_ids.candidate_qty, 7)

    def test_51_route(self):
        self.downstream(6, self.c)
        steps = self.plan().step_ids
        self.assertEqual(steps.mapped('proposed_qty'), [4, 6, 6])
        self.assertEqual(steps[2].prerequisite_id, steps[1])
        self.assertEqual(steps[1].destination_location_id.id, self.b.id)

    def test_52_revocation(self):
        self.manager.group_ids = [Command.link(self.env.ref('base.group_allow_export').id)]
        plan = self.plan()
        records = (plan, plan.line_ids, plan.step_ids)
        self.assertTrue(plan.export_data(['display_name'])['datas'])
        self.env['ir.access'].create(dict(
            name='Restricted warehouse', model_id=self.env['ir.model']._get_id('stock.move'),
            operation='r', domain=str([('id', '!=', self.original.move_ids.id)])))
        self.env.invalidate_all()
        for record in records:
            self.assertFalse(record.search_count([('id', '=', record.id)]))
            with self.assertRaises(AccessError):
                record.export_data(['display_name'])
        with self.assertRaises(AccessError):
            plan.action_refresh()

    def test_53_lifecycle_integrity(self):
        self.downstream(2)
        self.transfer(self.b, self.customer, 2, done=False).action_assign()

        def snapshot():
            self.env.flush_all()
            self.env.invalidate_all()
            data = {'cost': self.product.standard_price}
            for name, fields in {
                'stock.picking': ['state'], 'stock.move': ['state', 'quantity'],
                'stock.move.line': ['quantity', 'lot_id', 'location_id', 'location_dest_id'],
                'stock.location': ['usage'], 'stock.quant': ['quantity', 'reserved_quantity', 'lot_id'],
                'product.value': [], 'account.move': [], 'account.move.line': [],
            }.items():
                if name in self.env:
                    data[name] = self.env[name].search_read([], fields + ['write_date'], order='id')
            return data
        before = snapshot()
        plan = self.plan()
        plan.action_refresh()
        plan.line_ids.action_related_transfers()
        plan.action_archive_plan()
        self.assertEqual(before, snapshot())

    def test_54_switch(self):
        manager = self.manager.copy(dict(login='both.manager',
            company_ids=[Command.set((self.env.company | self.other).ids)]))
        wh = self.env['stock.warehouse'].search([('company_id', '=', self.other.id)], limit=1)
        if not wh:
            wh = self.env['stock.warehouse'].with_company(self.other).create(
                dict(name='Other site', code='OSB', company_id=self.other.id))
        route = dict(location_id=self.vendor.id, location_dest_id=wh.lot_stock_id.id)
        picking = self.env['stock.picking'].with_company(self.other).create(
            dict(route, picking_type_id=wh.in_type_id.id))
        move = self.env['stock.move'].with_company(self.other).create(dict(
            route, product_id=self.product.id, picking_id=picking.id,
            product_uom_qty=4, uom_id=self.product.uom_id.id))
        picking.action_confirm()
        move.quantity = 4
        move.picked = True
        picking.button_validate()
        plan = self.Plan.with_user(manager).with_context(allowed_company_ids=self.other.ids).create(
            dict(picking_id=picking.id, reason='Check other site'))
        self.assertEqual(plan.line_ids.candidate_qty, 4)
        for denied in (plan.with_context(allowed_company_ids=self.env.company.ids),
                       plan.with_user(self.manager).with_context(allowed_company_ids=self.env.company.ids)):
            with self.assertRaises(AccessError):
                denied.action_refresh()
            self.assertFalse(denied.search([('id', '=', plan.id)]))
        with self.assertRaises(AccessError):
            self.plan(picking)

    def test_55_copy_and_import(self):
        plan = self.plan()
        with self.assertRaises(AccessError):
            plan.copy()
        result = self.Plan.load(['picking_id/.id', 'reason', 'analysis_revision'],
                                [[str(self.original.id), 'Import', '99']])
        self.assertFalse(result['ids'])
        self.assertTrue(result['messages'])

    def test_56_refresh_delivery(self):
        plan = self.plan()
        pending = self.transfer(self.b, self.customer, 7, done=False)
        pending.action_assign()
        plan.action_refresh()
        self.assertEqual(plan.line_ids.candidate_qty, 3)
        pending.action_cancel()
        self.downstream(2)
        plan.action_refresh()
        self.assertEqual((plan.line_ids.candidate_qty, plan.line_ids.review_qty), (8, 2))



    def test_57_owner_package(self):
        owner = self.env['res.partner'].create({'name': 'Inventory owner'})
        package = self.env['stock.package'].create({})
        for field, value in [('owner_id', owner.id), ('result_package_id', package.id)]:
            source = self.transfer(self.vendor, self.c, 3, done=False)
            move = source.move_ids
            move.quantity = 3
            move.move_line_ids.write({field: value})
            move.picked = True
            source.button_validate()
            self.assertEqual(source.state, 'done')
            self.assertEqual(self.plan(source).line_ids.review_qty, 3)

    def test_58_scrap(self):
        location = self.env['stock.location'].search([
            ('usage', '=', 'inventory'), ('company_id', '=', self.env.company.id)], limit=1)
        self.assertTrue(location)
        move = self.env['stock.move'].create(dict(
            product_id=self.product.id, uom_id=self.product.uom_id.id, product_uom_qty=2,
            location_id=self.b.id, location_dest_id=location.id, is_scrap=True))
        move._action_confirm()
        move.quantity = 2
        move.picked = True
        move._action_done()
        self.assertEqual(self.plan().line_ids.review_qty, 2)

    def test_59_count(self):
        picking = self.original.with_user(self.manager)
        self.assertEqual(picking.reversal_plan_count, 0)
        self.plan()
        self.assertEqual(picking.reversal_plan_count, 1)



