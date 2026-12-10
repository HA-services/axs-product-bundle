import math
from collections import defaultdict

from odoo import _, api, fields, models


def line_uom(line):
    return line.product_uom_id if 'product_uom_id' in line._fields else line.product_uom


def move_uom(move):
    return move.uom_id if 'uom_id' in move._fields else move.product_uom


def move_done_qty(move):
    return move.quantity_done if 'quantity_done' in move._fields else move.quantity


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    axs_is_bundle = fields.Boolean(related='product_id.axs_is_bundle', string='Bundle')

    # ---------------------------------------------------------------- component progress
    def _axs_component_quantities(self, done_only):
        """Component quantity sent to the customer (minus returns), per component, in the component unit."""
        self.ensure_one()
        quantities = defaultdict(float)
        components = self.product_id.product_tmpl_id.axs_bundle_line_ids.mapped('product_id')
        for move in self.move_ids:
            if move.state == 'cancel' or getattr(move, 'scrapped', False) or move.product_id not in components:
                continue
            if done_only and move.state != 'done':
                continue
            qty = move_done_qty(move) if move.state == 'done' else move.product_uom_qty
            qty = move_uom(move)._compute_quantity(qty, move.product_id.uom_id, round=False)
            if move.location_dest_id.usage == 'customer':
                if not move.origin_returned_move_id or move.to_refund:
                    quantities[move.product_id.id] += qty
            elif move.to_refund:
                quantities[move.product_id.id] -= qty
        return quantities

    def _axs_bundle_progress(self, done_only, complete_only):
        """Bundles covered by the component moves, in the unit of the order line."""
        self.ensure_one()
        lines = self.product_id.product_tmpl_id.axs_bundle_line_ids
        if not lines:
            return 0.0
        quantities = self._axs_component_quantities(done_only)
        ratio = min(quantities.get(line.product_id.id, 0.0) / line.quantity for line in lines)
        bundle_uom = self.product_id.uom_id
        if complete_only:
            ratio = math.floor(ratio + 1e-9)  # a bundle counts once all of its components are there
        return bundle_uom._compute_quantity(ratio, line_uom(self), round=False)

    def _axs_bundle_lines(self):
        return self.filtered(lambda line: line.product_id.axs_is_bundle and line.qty_delivered_method == 'stock_move')

    def _compute_qty_delivered(self):
        bundles = self._axs_bundle_lines()
        super(SaleOrderLine, self - bundles)._compute_qty_delivered()
        for line in bundles:
            line.qty_delivered = line._axs_bundle_progress(done_only=True, complete_only=True)

    def _get_qty_procurement(self, previous_product_uom_qty=False):
        if self.product_id.axs_is_bundle:
            return self._axs_bundle_progress(done_only=False, complete_only=False)
        return super()._get_qty_procurement(previous_product_uom_qty)

    # ---------------------------------------------------------------- availability warning
    @api.onchange('product_id', 'product_uom_qty')
    def _onchange_axs_bundle_availability(self):
        if not self.product_id.axs_is_bundle or not self.product_uom_qty:
            return None
        warehouse = self.order_id.warehouse_id
        product = self.product_id.with_context(warehouse_id=warehouse.id, warehouse=warehouse.id) if warehouse \
            else self.product_id
        available = product._axs_bundle_quantities()['free_qty']
        wanted = line_uom(self)._compute_quantity(self.product_uom_qty, self.product_id.uom_id, round=False)
        if wanted <= available + 1e-9:
            return None
        short = []
        for line in self.product_id.product_tmpl_id.axs_bundle_line_ids:
            need = wanted * line.quantity
            free = line.product_id.with_context(product.env.context).free_qty
            if free < need:
                short.append(_('%(product)s: %(free)s available, %(need)s needed', product=line.product_id.display_name,
                               free='%g' % free, need='%g' % need))
        return {'warning': {
            'title': _('Not enough components for %s') % self.product_id.display_name,
            'message': _('Only %(available)s bundles can be made from the components in stock.\n%(details)s',
                         available='%g' % available, details='\n'.join(short)),
        }}
