import jwt
from jwt import InvalidTokenError


def get_user_id(token: str, secret: str) -> str:
    claims = jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        options={"require": ["sub", "exp"]},
    )

    user_id = claims.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise InvalidTokenError("Token subject must be a non-empty string")

    return user_id