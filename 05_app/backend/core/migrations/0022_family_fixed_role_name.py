from django.db import migrations, models
from django.db.models import Q, Value
from django.db.models.functions import Trim
from django.db.models.lookups import Exact


def reject_existing_role_conflicts(apps, schema_editor):
    PermissionRole = apps.get_model("core", "PermissionRole")
    SystemUser = apps.get_model("core", "SystemUser")
    using = schema_editor.connection.alias
    conflicts = []
    for role in PermissionRole.objects.using(using).all().only("pk", "role_name", "target_account_group"):
        fixed_name = role.role_name.strip() == "家族・本人"
        if (role.target_account_group == "職員系" and fixed_name) or (
            role.target_account_group == "家族・本人系" and not fixed_name
        ):
            conflicts.append((role.pk, role.target_account_group, role.role_name))
    if conflicts:
        details = ", ".join(f"id={pk}:{group}:{name!r}" for pk, group, name in conflicts[:10])
        raise RuntimeError(
            "No.2 fixed-role constraint migration stopped without changing data: "
            f"{len(conflicts)} conflicting role(s) exist ({details}). Resolve only after an approved review."
        )
    account_conflicts = []
    for account in SystemUser.objects.using(using).filter(account_type__in=("家族", "本人")).select_related("permission_role"):
        role = account.permission_role
        if role.target_account_group != "家族・本人系" or role.role_name.strip() != "家族・本人":
            account_conflicts.append((account.pk, role.pk, role.role_name))
    if account_conflicts:
        details = ", ".join(f"account={account_id}:role={role_id}:{name!r}" for account_id, role_id, name in account_conflicts[:10])
        raise RuntimeError(
            "No.1 family/person accounts with a non-fixed role exist; migration stopped without changing data: "
            f"{len(account_conflicts)} conflicting account(s) ({details}). Resolve only after an approved review."
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0021_notebook_notebookphotorelation_and_more")]

    operations = [
        migrations.RunPython(reject_existing_role_conflicts, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="permissionrole",
            name="core_role_name_reserved_fixed",
        ),
        migrations.AddConstraint(
            model_name="permissionrole",
            constraint=models.CheckConstraint(
                condition=(
                    (Q(target_account_group="職員系") & ~Exact(Trim("role_name"), Value("家族・本人")))
                    | (Q(target_account_group="家族・本人系") & Exact(Trim("role_name"), Value("家族・本人")))
                ),
                name="core_role_name_reserved_fixed",
            ),
        ),
    ]
