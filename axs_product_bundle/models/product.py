import math

import odoo
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# fields that make a product keep its own stock
STOCK_TYPE_FIELDS = ['type', 'is_storable'] if odoo.release.version_info[0] >= 18 else ['type', 'detailed_type']
PRICING = [('fixed', 'Fixed price'), ('sum', 'Sum of the components'),
           ('discount', 'Sum of the components less a discount')]


def is_storable(product):
    """Stock is kept for the product (Odoo 18+: is_storable, before: type 'product')."""
    if 'is_storable' in product._fields:
        return product.is_storable
    return product.type == 'product'


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    axs_is_bundle = fields.Boolean(
        string='Is a Bundle', copy=True,
        help='Sold as one product, delivered as its components. Stock is kept for the components only.')
    axs_bundle_line_ids = fields.One2many('axs.bundle.line', 'bundle_tmpl_id', string='Bundle Components', copy=True)
    axs_bundle_pricing = fields.Selection(
        PRICING, string='Bundle Price', default='fixed', required=True,
        help='Fixed: the sales price you enter. Otherwise the sales price follows the components.')
    axs_bundle_discount = fields.Float(string='Bundle Discount (%)', digits='Discount')
    axs_bundle_cost_auto = fields.Boolean(string='Cost from Components', default=True,
                                          help='The cost of the bundle is the cost of its components.')
    axs_bundle_show_components = fields.Boolean(
        string='Show Components on Documents', default=True,
        help='Print the components under the bundle on quotations, sales orders and invoices.')
    axs_components_price = fields.Monetary(string='Components Price', compute='_compute_axs_bundle_prices',
                                           currency_field='currency_id')
    axs_bundle_saving = fields.Monetary(string='Customer Saving', compute='_compute_axs_bundle_prices',
                                        currency_field='currency_id')
    axs_bundle_saving_pct = fields.Float(string='Saving (%)', compute='_compute_axs_bundle_prices', digits=(16, 1))
    axs_component_count = fields.Integer(string='Components', compute='_compute_axs_bundle_prices')
    axs_used_in_count = fields.Integer(string='In Bundles', compute='_compute_axs_used_in_count')
    axs_bundle_qty_available = fields.Float(string='Bundles On Hand', compute='_compute_axs_bundle_qty',
                                            digits='Product Unit of Measure')
    axs_bundle_virtual_available = fields.Float(string='Bundles Forecasted', compute='_compute_axs_bundle_qty',
                                                digits='Product Unit of Measure')
    axs_bundle_free_qty = fields.Float(string='Bundles Available', compute='_compute_axs_bundle_qty',
                                       digits='Product Unit of Measure')

    # ---------------------------------------------------------------- computes
    @api.depends('axs_bundle_line_ids.quantity', 'axs_bundle_line_ids.product_id.lst_price', 'list_price')
    def _compute_axs_bundle_prices(self):
        for template in self:
            total = sum(line.quantity * line.product_id.lst_price for line in template.axs_bundle_line_ids)
            template.axs_components_price = total
            template.axs_component_count = len(template.axs_bundle_line_ids)
            saving = total - template.list_price if template.axs_is_bundle else 0.0
            template.axs_bundle_saving = max(saving, 0.0)
            template.axs_bundle_saving_pct = (saving / total * 100.0) if total and saving > 0 else 0.0

    def _compute_axs_used_in_count(self):
        Line = self.env['axs.bundle.line']
        variants = self.mapped('product_variant_ids')
        counts = {}
        if variants:
            for line in Line.search_read([('product_id', 'in', variants.ids)], ['product_id', 'bundle_tmpl_id']):
                counts.setdefault(line['product_id'][0], set()).add(line['bundle_tmpl_id'][0])
        for template in self:
            bundles = set()
            for variant in template.product_variant_ids:
                bundles |= counts.get(variant.id, set())
            template.axs_used_in_count = len(bundles)

    @api.depends_context('warehouse', 'location', 'company')
    def _compute_axs_bundle_qty(self):
        # read every component's stock in one batch instead of once per bundle
        bundles = self.filtered('axs_is_bundle')
        components = bundles.axs_bundle_line_ids.product_id.with_context(self.env.context)
        quantities = {p.id: (p.qty_available, p.virtual_available, p.free_qty)
                      for p in components if is_storable(p)}
        for template in self:
            variant = template.product_variant_ids[:1]
            values = variant._axs_bundle_quantities(quantities) if template.axs_is_bundle and variant else {}
            template.axs_bundle_qty_available = values.get('qty_available', 0.0)
            template.axs_bundle_virtual_available = values.get('virtual_available', 0.0)
            template.axs_bundle_free_qty = values.get('free_qty', 0.0)

    # ---------------------------------------------------------------- rules
    @api.constrains('axs_is_bundle', 'axs_bundle_line_ids', *STOCK_TYPE_FIELDS)
    def _check_axs_bundle(self):
        for template in self.filtered('axs_is_bundle'):
            if is_storable(template) or template.type == 'service':
                raise ValidationError(_('The bundle "%s" must be a goods product without its own stock: stock is '
                                        'kept for its components.') % template.display_name)
            products = template.axs_bundle_line_ids.mapped('product_id')
            if len(products) != len(template.axs_bundle_line_ids):
                raise ValidationError(_('Each product can appear only once in the bundle "%s".')
                                      % template.display_name)
            if products.filtered(lambda p: p.product_tmpl_id == template or p.axs_is_bundle):
                raise ValidationError(_('A bundle cannot contain itself or another bundle ("%s").')
                                      % template.display_name)

    @api.constrains('axs_bundle_discount')
    def _check_axs_bundle_discount(self):
        for template in self:
            if not 0.0 <= template.axs_bundle_discount <= 100.0:
                raise ValidationError(_('The bundle discount must be between 0 and 100%.'))

    @api.onchange('axs_is_bundle')
    def _onchange_axs_is_bundle(self):
        if self.axs_is_bundle:
            self.type = 'consu'
            if 'is_storable' in self._fields:
                self.is_storable = False
            elif 'detailed_type' in self._fields:
                self.detailed_type = 'consu'

    @api.onchange('axs_bundle_pricing', 'axs_bundle_discount', 'axs_bundle_line_ids')
    def _onchange_axs_bundle_pricing(self):
        if self.axs_is_bundle and self.axs_bundle_pricing != 'fixed':
            self.list_price = self._axs_bundle_price()
        if self.axs_is_bundle and self.axs_bundle_cost_auto:
            self.standard_price = self._axs_bundle_cost()

    # ---------------------------------------------------------------- prices
    def _axs_bundle_price(self):
        self.ensure_one()
        total = sum(line.quantity * line.product_id.lst_price for line in self.axs_bundle_line_ids)
        if self.axs_bundle_pricing == 'discount':
            total *= 1.0 - (self.axs_bundle_discount or 0.0) / 100.0
        return self.currency_id.round(total) if self.currency_id else total

    def _axs_bundle_cost(self):
        self.ensure_one()
        return sum(line.quantity * line.product_id.standard_price for line in self.axs_bundle_line_ids)

    def _axs_sync_bundle_prices(self):
        """Keep computed sales prices and costs of bundles in line with their components."""
        for template in self.filtered('axs_is_bundle'):
            values = {}
            if template.axs_bundle_pricing != 'fixed':
                price = template._axs_bundle_price()
                if template.currency_id.compare_amounts(price, template.list_price):
                    values['list_price'] = price
            if template.axs_bundle_cost_auto:
                cost = template._axs_bundle_cost()
                if abs(cost - template.standard_price) > 1e-6:
                    values['standard_price'] = cost
            if values:
                template.with_context(axs_bundle_sync=True).write(values)

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        templates._axs_sync_bundle_prices()
        return templates

    def write(self, vals):
        result = super().write(vals)
        if self.env.context.get('axs_bundle_sync'):
            return result
        keys = {'axs_is_bundle', 'axs_bundle_pricing', 'axs_bundle_discount', 'axs_bundle_cost_auto',
                'axs_bundle_line_ids', 'list_price', 'standard_price'}
        if keys & set(vals):
            self._axs_sync_bundle_prices()
            if {'list_price', 'standard_price'} & set(vals):
                self.product_variant_ids._axs_bundles_using().bundle_tmpl_id._axs_sync_bundle_prices()
        return result

    # ---------------------------------------------------------------- actions
    def action_axs_used_in(self):
        self.ensure_one()
        bundles = self.product_variant_ids._axs_bundles_using().bundle_tmpl_id
        action = self.env['ir.actions.act_window']._for_xml_id('axs_product_bundle.action_bundle_products')
        action.update({'domain': [('id', 'in', bundles.ids)], 'name': _('Bundles with %s') % self.display_name})
        return action


class ProductProduct(models.Model):
    _inherit = 'product.product'

    axs_is_bundle = fields.Boolean(related='product_tmpl_id.axs_is_bundle', store=True, index=True)

    def _axs_bundles_using(self):
        """Bundle lines that contain these products."""
        if not self:
            return self.env['axs.bundle.line']
        return self.env['axs.bundle.line'].search([('product_id', 'in', self.ids)])

    def _axs_bundle_quantities(self, quantities=None):
        """How many complete bundles the components allow: on hand, forecasted and free.

        ``quantities`` optionally maps component ids to (on hand, forecasted, free) already read in batch.
        """
        self.ensure_one()
        lines = self.product_tmpl_id.axs_bundle_line_ids
        storable_lines = lines.filtered(lambda l: is_storable(l.product_id))
        if not storable_lines:
            return {'qty_available': 0.0, 'virtual_available': 0.0, 'free_qty': 0.0}
        if quantities is None or any(line.product_id.id not in quantities for line in storable_lines):
            components = storable_lines.mapped('product_id').with_context(self.env.context)
            quantities = {p.id: (p.qty_available, p.virtual_available, p.free_qty) for p in components}
        result = {}
        for index, key in enumerate(('qty_available', 'virtual_available', 'free_qty')):
            ratios = [quantities[line.product_id.id][index] / line.quantity for line in storable_lines
                      if line.quantity > 0]
            result[key] = float(math.floor(min(ratios) + 1e-9)) if ratios else 0.0  # complete bundles only
        return result


class AxsBundleLine(models.Model):
    _name = 'axs.bundle.line'
    _description = 'Bundle Component'
    _order = 'sequence, id'

    bundle_tmpl_id = fields.Many2one('product.template', string='Bundle', required=True, ondelete='cascade',
                                     index=True)
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one('product.product', string='Component', required=True, ondelete='restrict',
                                 index=True, domain=[('axs_is_bundle', '=', False), ('type', '!=', 'service')])
    quantity = fields.Float(default=1.0, digits='Product Unit of Measure', required=True)
    uom_id = fields.Many2one(related='product_id.uom_id', string='Unit')
    company_id = fields.Many2one(related='bundle_tmpl_id.company_id')
    currency_id = fields.Many2one(related='bundle_tmpl_id.currency_id')
    unit_price = fields.Float(related='product_id.lst_price', string='Unit Price', digits='Product Price')
    subtotal = fields.Monetary(compute='_compute_subtotal', string='Subtotal')
    qty_available = fields.Float(related='product_id.qty_available', string='On Hand')

    @api.constrains('quantity')
    def _check_quantity(self):
        if any(line.quantity <= 0 for line in self):
            raise ValidationError(_('Component quantities must be positive.'))

    @api.depends('quantity', 'product_id.lst_price')
    def _compute_subtotal(self):
        for line in self:
            line.subtotal = line.quantity * line.product_id.lst_price
