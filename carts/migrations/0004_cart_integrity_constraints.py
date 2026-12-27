from django.db import migrations, models
from django.db.models import Count, Q


def validate_existing_cart_rows(apps, schema_editor):
    Cart = apps.get_model('carts', 'Cart')
    db = schema_editor.connection.alias
    invalid_owner_ids = list(
        Cart.objects.using(db).filter(
            Q(user__isnull=True, session_key__isnull=True)
            | Q(user__isnull=False) & ~Q(session_key__isnull=True)
            | Q(user__isnull=True, session_key='')
        ).values_list('id', flat=True)[:10]
    )
    invalid_quantity_ids = list(
        Cart.objects.using(db).filter(quantity__lte=0).values_list('id', flat=True)[:10]
    )
    duplicate_user = list(
        Cart.objects.using(db).filter(user__isnull=False)
        .values('user_id', 'product_id').annotate(total=Count('id'))
        .filter(total__gt=1).values_list('user_id', 'product_id')[:10]
    )
    duplicate_guest = list(
        Cart.objects.using(db).filter(
            user__isnull=True, session_key__isnull=False
        ).exclude(session_key='')
        .values('session_key', 'product_id').annotate(total=Count('id'))
        .filter(total__gt=1).values_list('session_key', 'product_id')[:10]
    )
    if invalid_owner_ids or invalid_quantity_ids or duplicate_user or duplicate_guest:
        raise RuntimeError(
            'Cart integrity migration stopped without changing data. '
            f'Invalid owner rows (first 10 IDs): {invalid_owner_ids}; '
            f'non-positive quantity rows (first 10 IDs): {invalid_quantity_ids}; '
            f'duplicate user/product pairs (first 10): {duplicate_user}; '
            f'duplicate guest-session/product pairs (first 10): {duplicate_guest}. '
            'Resolve these rows explicitly, then rerun migrations.'
        )


class Migration(migrations.Migration):
    dependencies = [
        ('carts', '0003_alter_cart_options_alter_cart_created_timestamp_and_more'),
        ('goods', '0006_alter_product_description'),
    ]

    operations = [
        migrations.RunPython(validate_existing_cart_rows, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='cart',
            name='quantity',
            field=models.PositiveSmallIntegerField(default=1, verbose_name='Quantity'),
        ),
        migrations.AddConstraint(
            model_name='cart',
            constraint=models.CheckConstraint(
                condition=Q(quantity__gt=0), name='cart_quantity_positive'
            ),
        ),
        migrations.AddConstraint(
            model_name='cart',
            constraint=models.CheckConstraint(
                condition=(
                    Q(user__isnull=False, session_key__isnull=True)
                    | Q(user__isnull=True, session_key__isnull=False) & ~Q(session_key='')
                ),
                name='cart_exactly_one_owner',
            ),
        ),
        migrations.AddConstraint(
            model_name='cart',
            constraint=models.UniqueConstraint(
                fields=('user', 'product'),
                condition=Q(user__isnull=False),
                name='cart_unique_user_product',
            ),
        ),
        migrations.AddConstraint(
            model_name='cart',
            constraint=models.UniqueConstraint(
                fields=('session_key', 'product'),
                condition=Q(user__isnull=True, session_key__isnull=False) & ~Q(session_key=''),
                name='cart_unique_session_product',
            ),
        ),
    ]
