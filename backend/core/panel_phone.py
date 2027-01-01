"""Que telefonos son el mismo celular para el PANEL (#397, 2026-12-28).

Un celular argentino es 54 + 9 + codigo de area + abonado (los dos ultimos
suman 10 digitos); marcado dentro del pais es 0 + area + 15 + abonado. Solo se
iguala un numero que trae la marca de celular (el 9 o el 15) y un codigo de
area de la lista. Todo lo demas (un fijo, diez digitos sueltos, un pedazo, un
numero de otro pais) queda por igualdad de digitos: no se adivina el area ni
si es un celular.

Solo compara. ``users.phone`` se guarda como siempre
(``core.validation.normalize_client_phone``), porque el portal, la lista de
espera y el OTP buscan ese texto exacto. No es ``core.whatsapp_phone``, que
toma por celular cualquier numero de diez digitos.
"""

from __future__ import annotations

# Los 300 indicativos interurbanos de ENACOM, leidos el 2026-12-28:
# https://www.enacom.gob.ar/indicativos-interurbanos_p366
# Coinciden con los de libphonenumber (metadata AR).
AREA_CODES = frozenset(
    """
    11
    220 221 223 230 236 237 249 260 261 263 264 266 280 291 294 297 298 299
    336 341 342 343 345 348 351 353 358 362 364 370 376 379 380 381 383 385
    387 388
    2202 2221 2223 2224 2225 2226 2227 2229 2241 2242 2243 2244 2245 2246
    2252 2254 2255 2257 2261 2262 2264 2265 2266 2267 2268 2271 2272 2273
    2274 2281 2283 2284 2285 2286 2291 2292 2296 2297 2302 2314 2316 2317
    2320 2323 2324 2325 2326 2331 2333 2334 2335 2336 2337 2338 2342 2343
    2344 2345 2346 2352 2353 2354 2355 2356 2357 2358 2392 2393 2394 2395
    2396 2473 2474 2475 2477 2478 2622 2624 2625 2626 2646 2647 2648 2651
    2655 2656 2657 2658 2901 2902 2903 2920 2921 2922 2923 2924 2925 2926
    2927 2928 2929 2931 2932 2933 2934 2935 2936 2940 2942 2945 2946 2948
    2952 2953 2954 2962 2963 2964 2966 2972 2982 2983
    3327 3329 3382 3385 3387 3388 3400 3401 3402 3404 3405 3406 3407 3408
    3409 3435 3436 3437 3438 3442 3444 3445 3446 3447 3454 3455 3456 3458
    3460 3462 3463 3464 3465 3466 3467 3468 3469 3471 3472 3476 3482 3483
    3487 3489 3491 3492 3493 3496 3497 3498 3521 3522 3524 3525 3532 3533
    3537 3541 3542 3543 3544 3546 3547 3548 3549 3562 3563 3564 3571 3572
    3573 3574 3575 3576 3582 3583 3584 3585 3711 3715 3716 3718 3721 3725
    3731 3734 3735 3741 3743 3751 3754 3755 3756 3757 3758 3772 3773 3774
    3775 3777 3781 3782 3786 3821 3825 3826 3827 3832 3835 3837 3838 3841
    3843 3844 3845 3846 3854 3855 3856 3857 3858 3861 3862 3863 3865 3867
    3868 3869 3873 3876 3877 3878 3885 3886 3887 3888 3891 3892 3894
    """.split()
)

_MOBILE = "549"
_LOCAL_MOBILE = "15"
_NATIONAL_LENGTH = 10
# Lo que puede ir delante de area + 15 + abonado.
_PREFIXES = ("0", "", "54", _MOBILE)


def _area_lengths(number: str) -> list[int]:
    """Largos de codigo de area con los que se puede leer ``number``. Algunos
    codigos de 3 digitos son el comienzo de uno de 4 (343 y 3435)."""
    return [size for size in (2, 3, 4) if number[:size] in AREA_CODES]


def _national_mobile(digits: str) -> str | None:
    """Area + abonado si ``digits`` es un celular completo; ``None`` si no."""
    if len(digits) == len(_MOBILE) + _NATIONAL_LENGTH and digits.startswith(_MOBILE):
        national = digits.removeprefix(_MOBILE)
        return national if _area_lengths(national) else None
    for prefix in _PREFIXES:
        size = len(prefix) + _NATIONAL_LENGTH + len(_LOCAL_MOBILE)
        if len(digits) != size or not digits.startswith(prefix):
            continue
        rest = digits.removeprefix(prefix)
        # A lo sumo un largo tiene el 15 justo despues del area.
        for area in _area_lengths(rest):
            if rest.startswith(_LOCAL_MOBILE, area):
                return rest[:area] + rest[area + len(_LOCAL_MOBILE) :]
    return None


def panel_phone_key(digits: str) -> str:
    """Una clave por identidad: 549 + area + abonado, o los mismos digitos."""
    national = _national_mobile(digits)
    return _MOBILE + national if national else digits


def panel_phone_forms(digits: str) -> list[str]:
    """Todas las formas en que puede estar guardado ese mismo telefono: las que
    tienen su misma ``panel_phone_key``."""
    national = _national_mobile(digits)
    if national is None:
        return [digits]
    return [_MOBILE + national] + [
        prefix + national[:area] + _LOCAL_MOBILE + national[area:]
        for prefix in _PREFIXES
        for area in _area_lengths(national)
    ]
