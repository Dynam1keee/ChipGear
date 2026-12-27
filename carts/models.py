from django.db import models
from django.db.models import Q

from goods.models import Product
from users.models import User


class CartQuerySet(models.QuerySet):
    def total_price(self):
        return sum(cart.products_price() for cart in self)

    def total_quantity(self):
        if self:
            return sum(cart.quantity for cart in self)
        return 0


class Cart(models.Model):
    user = models.ForeignKey(to=User, on_delete=models.CASCADE, blank=True, null=True, verbose_name='User')
    product = models.ForeignKey(to=Product, on_delete=models.CASCADE, verbose_name='Product')
    quantity = models.PositiveSmallIntegerField(default=1, verbose_name='Quantity')
    session_key = models.CharField(max_length=32, null=True, blank=True)
    created_timestamp = models.DateTimeField(auto_now_add=True, verbose_name='Date added')

    class Meta:
        db_table = 'cart'
        verbose_name = 'Cart'
        verbose_name_plural = 'Carts'
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name='cart_quantity_positive',
            ),
            models.CheckConstraint(
                condition=(
                    Q(user__isnull=False, session_key__isnull=True)
                    | Q(user__isnull=True, session_key__isnull=False) & ~Q(session_key='')
                ),
                name='cart_exactly_one_owner',
            ),
            models.UniqueConstraint(
                fields=['user', 'product'],
                condition=Q(user__isnull=False),
                name='cart_unique_user_product',
            ),
            models.UniqueConstraint(
                fields=['session_key', 'product'],
                condition=Q(user__isnull=True, session_key__isnull=False) & ~Q(session_key=''),
                name='cart_unique_session_product',
            ),
        ]

    objects = CartQuerySet().as_manager()

    def products_price(self):
        return round(self.product.sell_price() * self.quantity, 2)

    def __str__(self):
        if self.user:
            return f'User: {self.user.username} | Product: {self.product.name} | Quantity: {self.quantity}'
        return f'Abandoned cart | Product: {self.product.name} | Quantity: {self.quantity}'
