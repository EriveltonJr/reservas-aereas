from app.politicas import TAMANHO_MAXIMO_FOTO_KB

TIPOS_DE_IMAGEM = ("image/jpeg", "image/png", "image/webp")
TAMANHO_MAXIMO_FOTO = TAMANHO_MAXIMO_FOTO_KB * 1024


class ImagemInvalida(ValueError):
    pass


def tipo_da_imagem(conteudo: bytes) -> str | None:
    if conteudo.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if conteudo.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP":
        return "image/webp"
    return None


def validar_imagem(conteudo: bytes) -> str:
    if len(conteudo) > TAMANHO_MAXIMO_FOTO:
        raise ImagemInvalida(f"A imagem deve ter no máximo {TAMANHO_MAXIMO_FOTO_KB} KB")
    tipo = tipo_da_imagem(conteudo)
    if tipo is None:
        raise ImagemInvalida("O arquivo não é uma imagem JPG, PNG ou WebP válida")
    return tipo
