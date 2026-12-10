from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install', 'axs_bundle')
class TestProductBundle(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.warehouse = env['stock.warehouse'].search([('company_id', '=', env.company.id)], limit=1)
        cls.stock = cls.warehouse.lot_stock_id
        cls.customer = env['res.partner'].create({'name': 'AXS Bundle Customer'})
        cls.towel = cls._product('AXS Towel', 10.0, 4.0)
        cls.soap = cls._product('AXS Soap', 3.0, 1.0)
        cls.mat = cls._product('AXS Bath Mat', 25.0, 9.0)
        cls.bundle = cls._bundle('AXS Bath Set', [(cls.towel, 2), (cls.soap, 3), (cls.mat, 1)], pricing='discount',
                                 discount=10.0)
        cls.bundle_product = cls.bundle.product_variant_id

    @classmethod
    def _product(cls, name, price, cost, storable=True):
        Product = cls.env['product.product']
        values = {'name': name, 'list_price': price, 'standard_price': cost}
        if 'is_storable' in Product._fields:
            values.update(type='consu', is_storable=storable)
        else:
            values.update(type='product' if storable else 'consu')
        return Product.create(values)

    @classmethod
    def _bundle(cls, name, components, pricing='fixed', discount=0.0, price=0.0):
        return cls.env['product.template'].create({
            'name': name, 'type': 'consu', 'axs_is_bundle': True, 'list_price': price, 'sale_ok': True,
            'axs_bundle_pricing': pricing, 'axs_bundle_discount': discount,
            'axs_bundle_line_ids': [(0, 0, {'product_id': p.id, 'quantity': q}) for p, q in components]})

    def _stock(self, product, qty):
        self.env['stock.quant']._update_available_quantity(product, self.stock, qty)

    def _order(self, qty):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'warehouse_id': self.warehouse.id,
            'order_line': [(0, 0, {'product_id': self.bundle_product.id, 'product_uom_qty': qty})]})
        order.action_confirm()
        return order

    def _done_qty(self, move):
        return move.quantity_done if 'quantity_done' in move._fields else move.quantity

    def _deliver(self, picking, quantities):
        """Deliver the given quantity per component; the rest goes to a backorder."""
        for move in picking.move_ids:
            qty = quantities.get(move.product_id, move.product_uom_qty)
            if 'quantity_done' in move._fields:
                move.quantity_done = qty
            else:
                move.quantity = qty
                move.picked = True
        picking.with_context(cancel_backorder=False)._action_done()

    # ---------------------------------------------------------------- definition and prices
    def test_prices_and_cost(self):
        self.assertAlmostEqual(self.bundle.axs_components_price, 2 * 10 + 3 * 3 + 25)
        self.assertAlmostEqual(self.bundle.list_price, 54 * 0.9)
        self.assertAlmostEqual(self.bundle.standard_price, 2 * 4 + 3 * 1 + 9)
        self.assertAlmostEqual(self.bundle.axs_bundle_saving, 5.4)
        self.assertAlmostEqual(self.bundle.axs_bundle_saving_pct, 10.0)
        self.soap.product_tmpl_id.list_price = 5.0
        self.assertAlmostEqual(self.bundle.list_price, (20 + 15 + 25) * 0.9)
        self.bundle.write({'axs_bundle_pricing': 'sum'})
        self.assertAlmostEqual(self.bundle.list_price, 60.0)
        self.bundle.write({'axs_bundle_pricing': 'fixed', 'list_price': 49.0})
        self.soap.product_tmpl_id.list_price = 6.0
        self.assertAlmostEqual(self.bundle.list_price, 49.0)
        self.assertEqual(self.soap.product_tmpl_id.axs_used_in_count, 1)
        action = self.soap.product_tmpl_id.action_axs_used_in()
        self.assertEqual(self.env['product.template'].search(action['domain']), self.bundle)

    def test_constraints(self):
        with self.assertRaises(ValidationError):
            self._bundle('AXS Double', [(self.towel, 1), (self.towel, 2)])
        with self.assertRaises(ValidationError):
            self._bundle('AXS Nested', [(self.bundle_product, 1)])
        with self.assertRaises(ValidationError):
            self.bundle.axs_bundle_discount = 120
        with self.assertRaises(ValidationError):
            self._bundle('AXS Zero', [(self.towel, 0)])
        storable = {'is_storable': True} if 'is_storable' in self.bundle._fields else {'type': 'product'}
        with self.assertRaises(ValidationError):
            self.bundle.write(storable)

    def test_form_switches_to_goods(self):
        form = Form(self.env['product.template'])
        form.name = 'AXS Form Bundle'
        form.axs_is_bundle = True
        self.assertEqual(form.type, 'consu')
        with form.axs_bundle_line_ids.new() as line:
            line.product_id = self.towel
            line.quantity = 2
        form.axs_bundle_pricing = 'sum'
        self.assertAlmostEqual(form.list_price, 20.0)
        record = form.save()
        self.assertTrue(record.axs_is_bundle)
        self.assertAlmostEqual(record.list_price, 20.0)

    # ---------------------------------------------------------------- stock
    def test_availability(self):
        self.assertEqual(self.bundle.axs_bundle_qty_available, 0)
        self._stock(self.towel, 9)
        self._stock(self.soap, 30)
        self._stock(self.mat, 10)
        self.env.invalidate_all()
        self.assertEqual(self.bundle.axs_bundle_qty_available, 4)  # 9 towels make 4 sets
        self.assertEqual(self.bundle_product._axs_bundle_quantities()['free_qty'], 4)

    def test_sale_delivery_invoice(self):
        self._stock(self.towel, 20)
        self._stock(self.soap, 30)
        self._stock(self.mat, 10)
        order = self._order(3)
        line = order.order_line
        picking = order.picking_ids
        self.assertEqual(len(picking), 1)
        moves = {m.product_id: m.product_uom_qty for m in picking.move_ids}
        self.assertEqual(moves, {self.towel: 6, self.soap: 9, self.mat: 3})
        self.assertEqual(set(picking.move_ids.mapped('axs_bundle_id')), {self.bundle_product})
        self.assertEqual(line.qty_delivered, 0)
        # partial: everything for one set, towels for two
        self._deliver(picking, {self.towel: 4, self.soap: 3, self.mat: 1})
        self.assertEqual(line.qty_delivered, 1)
        backorder = order.picking_ids - picking
        self.assertEqual(len(backorder), 1)
        self._deliver(backorder, {})
        self.assertEqual(line.qty_delivered, 3)
        invoice = order._create_invoices()
        self.assertEqual(invoice.invoice_line_ids.product_id, self.bundle_product)
        self.assertEqual(invoice.invoice_line_ids.quantity, 3)

    def test_quantity_change_and_return(self):
        self._stock(self.towel, 20)
        self._stock(self.soap, 30)
        self._stock(self.mat, 10)
        order = self._order(2)
        line = order.order_line
        line.product_uom_qty = 3
        towels = order.picking_ids.move_ids.filtered(lambda m: m.product_id == self.towel and m.state != 'cancel')
        self.assertEqual(sum(towels.mapped('product_uom_qty')), 6)  # one more set, not three
        self._deliver(order.picking_ids, {})
        self.assertEqual(line.qty_delivered, 3)
        # a returned towel set: one complete set less
        out = order.picking_ids.move_ids.filtered(lambda m: m.product_id == self.towel)[:1]
        values = {'product_id': self.towel.id, 'product_uom_qty': 2, 'location_id': out.location_dest_id.id,
                  'location_dest_id': self.stock.id, 'origin_returned_move_id': out.id, 'to_refund': True,
                  'sale_line_id': line.id, 'company_id': order.company_id.id}
        Move = self.env['stock.move']
        if 'name' in Move._fields:
            values['name'] = 'AXS return'
        values['uom_id' if 'uom_id' in Move._fields else 'product_uom'] = self.towel.uom_id.id
        back = Move.create(values)
        back._action_confirm()
        back._action_assign()
        if 'quantity_done' in back._fields:
            back.quantity_done = 2
        else:
            back.quantity = 2
            back.picked = True
        back._action_done()
        line.invalidate_recordset(['qty_delivered'])
        line._compute_qty_delivered()
        self.assertEqual(line.qty_delivered, 2)

    def test_warning_and_report(self):
        self._stock(self.towel, 2)
        self._stock(self.soap, 30)
        self._stock(self.mat, 10)
        line = self.env['sale.order.line'].new({'product_id': self.bundle_product.id, 'product_uom_qty': 3})
        warning = line._onchange_axs_bundle_availability()
        self.assertIn('Only 1 bundles', warning['warning']['message'])
        self.assertIn('AXS Towel', warning['warning']['message'])
        line.product_uom_qty = 1
        self.assertFalse(line._onchange_axs_bundle_availability())
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [(0, 0, {'product_id': self.bundle_product.id, 'product_uom_qty': 2})]})
        Report = self.env['ir.actions.report']
        try:
            html = Report._render_qweb_html('sale.report_saleorder', order.ids)[0]
        except TypeError:  # Odoo 16
            html = self.env.ref('sale.action_report_saleorder')._render_qweb_html(order.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertIn('o_axs_bundle_components', html)
        self.assertIn('AXS Bath Mat', html)
        self.bundle.axs_bundle_show_components = False
        try:
            html = Report._render_qweb_html('sale.report_saleorder', order.ids)[0]
        except TypeError:
            html = self.env.ref('sale.action_report_saleorder')._render_qweb_html(order.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertNotIn('o_axs_bundle_components', html)

    def test_access(self):
        Users = self.env['res.users'].with_context(no_reset_password=True)
        groups = 'group_ids' if 'group_ids' in Users._fields else 'groups_id'
        salesman = Users.create({'name': 'AXS Salesman', 'login': 'axs_bundle_salesman',
                                 groups: [(6, 0, self.env.ref('sales_team.group_sale_salesman').ids)]})
        lines = self.bundle.axs_bundle_line_ids.with_user(salesman)
        self.assertEqual(len(lines.read(['quantity'])), 3)
        with self.assertRaises(AccessError):
            lines[0].write({'quantity': 5})
