from django.db import migrations, models
from django.db.models import Q


def validate_existing_products(apps, schema_editor):
    Product = apps.get_model('goods', 'Product')
    db = schema_editor.connection.alias
    invalid_prices = list(
        Product.objects.using(db).filter(price__lt=0).values_list('id', 'price')[:10]
    )
    invalid_discounts = list(
        Product.objects.using(db).filter(discount__gt=100).values_list('id', 'discount')[:10]
    )
    if invalid_prices or invalid_discounts:
        raise RuntimeError(
            'Product integrity migration stopped without changing data. '
            f'Negative prices (first 10 ID/value pairs): {invalid_prices}; '
            f'discounts above 100 (first 10 ID/value pairs): {invalid_discounts}. '
            'Correct these products explicitly, then rerun migrations.'
        )


class Migration(migrations.Migration):
    dependencies = [
        ('goods', '0006_alter_product_description'),
    ]

    operations = [
        migrations.RunPython(validate_existing_products, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='product',
            constraint=models.CheckConstraint(
                condition=Q(price__gte=0), name='product_price_non_negative'
            ),
        ),
        migrations.AddConstraint(
            model_name='product',
            constraint=models.CheckConstraint(
                condition=Q(discount__lte=100), name='product_discount_at_most_100'
            ),
        ),
    ]
