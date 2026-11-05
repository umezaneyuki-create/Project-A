from django.contrib.auth.base_user import BaseUserManager


class SystemUserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, login_identifier, password=None, **extra_fields):
        if not login_identifier or not login_identifier.strip():
            raise ValueError("A login identifier is required.")

        user = self.model(login_identifier=login_identifier, **extra_fields)
        if password is None:
            user.set_unusable_password()
        else:
            user.set_password(password)
        user.save(using=self._db)
        return user
