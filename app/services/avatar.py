from collections.abc import Sequence
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.models import Avatar
from app.repositories.interfaces import AvatarRepository, UserRepository
from app.schemas.avatar import AvatarGallery, AvatarOut

MAX_AVATAR_BYTES = 5 * 1024 * 1024
MAX_AVATARS = 20


def prepare_avatar(data: bytes) -> bytes:
    """Decode and re-encode pixels, discarding original metadata and file contents."""
    if len(data) > MAX_AVATAR_BYTES:
        raise DomainValidationError("invalid_avatar", "Файл превышает 5 МиБ")
    try:
        with Image.open(BytesIO(data)) as source:
            if (
                source.format not in {"JPEG", "PNG", "WEBP"}
                or getattr(source, "n_frames", 1) != 1
                or max(source.size) > 4096
                or source.width * source.height > 16_000_000
            ):
                raise ValueError("Unsupported image")
            source.verify()
        # verify() consumes the decoder; reopen the validated bytes for pixel processing.
        with Image.open(BytesIO(data)) as source:
            oriented = ImageOps.exif_transpose(source)
            side = min(512, *oriented.size)
            image = ImageOps.fit(oriented.convert("RGBA"), (side, side))
            # A fresh image carries only pixel data, including no EXIF/ICC metadata.
            clean = Image.new("RGBA", image.size)
            clean.paste(image)
            output = BytesIO()
            clean.save(output, format="WEBP", quality=85)
            return output.getvalue()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
        raise DomainValidationError(
            "invalid_avatar",
            "Нужно статическое фото JPEG, PNG или WebP до 4096 px и 16 млн пикселей",
        ) from exc


def to_avatar(avatar: Avatar) -> AvatarOut:
    return AvatarOut(
        id=avatar.id, url=f"/api/v1/avatars/{avatar.id}/image", created_at=avatar.created_at
    )


class AvatarService:
    def __init__(self, avatars: AvatarRepository, users: UserRepository) -> None:
        self._avatars = avatars
        self._users = users

    async def current_for_users(self, user_ids: Sequence[int]) -> dict[int, AvatarOut]:
        return {a.user_id: to_avatar(a) for a in await self._avatars.current_for_users(user_ids)}

    async def current(self, user_id: int) -> AvatarOut | None:
        return (await self.current_for_users([user_id])).get(user_id)

    async def gallery(self, user_id: int) -> AvatarGallery:
        if await self._users.get_by_id(user_id) is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        avatars = await self._avatars.list_for_user(user_id)
        return AvatarGallery(
            current_avatar=next((to_avatar(a) for a in avatars if a.is_current), None),
            previous_avatars=[to_avatar(a) for a in avatars if not a.is_current],
        )

    async def upload(self, user_id: int, image: bytes) -> AvatarOut:
        await self._lock(user_id)
        if len(await self._avatars.list_for_user(user_id)) >= MAX_AVATARS:
            raise ConflictError(
                "avatar_limit_reached", "Удалите одно из 20 фото перед загрузкой нового"
            )
        avatar = await self._avatars.add(user_id, image)
        await self._avatars.select(user_id, avatar.id)
        return to_avatar(avatar)

    async def select(self, user_id: int, avatar_id: int | None) -> AvatarOut | None:
        await self._lock(user_id)
        if avatar_id is not None:
            avatars = await self._avatars.list_for_user(user_id)
            if not any(a.id == avatar_id for a in avatars):
                raise NotFoundError("avatar_not_found", "Фото не найдено")
        await self._avatars.select(user_id, avatar_id)
        return await self.current(user_id)

    async def delete(self, user_id: int, avatar_id: int) -> None:
        await self._lock(user_id)
        if not await self._avatars.delete(user_id, avatar_id):
            raise NotFoundError("avatar_not_found", "Фото не найдено")

    async def image(self, avatar_id: int) -> bytes:
        image = await self._avatars.get_image(avatar_id)
        if image is None:
            raise NotFoundError("avatar_not_found", "Фото не найдено")
        return image

    async def _lock(self, user_id: int) -> None:
        if await self._users.get_by_id_for_update(user_id) is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
