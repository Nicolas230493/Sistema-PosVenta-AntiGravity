from . import throttle


def record_login_failure(sender, credentials, request=None, **kwargs):
    if request is not None and getattr(request, 'login_locked_seconds', 0):
        return
    throttle.register_failure(credentials.get('username', ''), request)


def reset_login_attempts(sender, request, user, **kwargs):
    throttle.reset_user(user.get_username(), request)
