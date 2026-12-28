"""Identidad telefonica del panel (``core/panel_phone.py``, 2026-12-28)."""

import pytest

from core.panel_phone import AREA_CODES, panel_phone_forms, panel_phone_key

BUENOS_AIRES = "5491155550001"
TUCUMAN = "5493815551234"
RIO_GALLEGOS = "5492966412345"


@pytest.mark.parametrize(
    ("digitos", "clave"),
    [
        ("5491155550001", BUENOS_AIRES),
        ("0111555550001", BUENOS_AIRES),
        ("111555550001", BUENOS_AIRES),
        ("54111555550001", BUENOS_AIRES),
        ("549111555550001", BUENOS_AIRES),
        ("0381155551234", TUCUMAN),
        ("381155551234", TUCUMAN),
        ("029661541" + "2345", RIO_GALLEGOS),
        # El 15 del abonado no es el prefijo: solo se saca el que sigue al area.
        ("0381155155155", "5493815155155"),
    ],
)
def test_un_celular_completo_tiene_una_sola_clave(digitos: str, clave: str) -> None:
    assert panel_phone_key(digitos) == clave


@pytest.mark.parametrize(
    "digitos",
    [
        "1155550001",  # diez digitos: puede ser un fijo
        "01155550001",
        "541155550001",  # internacional sin 9: fijo
        "55550001",
        "1555550001",  # 15 sin area
        "91155550001",
        "5492005550001",  # 200 no es un codigo de area
        "0200155550001",
        "12025550123",
        "549115555000",  # incompleto
        "54911555500012",
    ],
)
def test_lo_que_no_es_un_celular_seguro_queda_por_igualdad(digitos: str) -> None:
    assert panel_phone_key(digitos) == digitos
    assert panel_phone_forms(digitos) == [digitos]


def test_todas_las_formas_de_un_numero_vuelven_a_la_misma_clave() -> None:
    """La busqueda y el lock usan esto: una forma con otra clave dejaria pasar
    una ficha repetida."""
    for area in AREA_CODES:
        for relleno in ("55500012", "15155150", "15000015"):
            clave = "549" + (area + relleno)[:10]
            formas = panel_phone_forms(clave)
            assert clave in formas
            assert f"0{area}15{clave[3 + len(area) :]}" in formas
            for forma in formas:
                assert panel_phone_key(forma) == clave, (area, forma)
                assert sorted(panel_phone_forms(forma)) == sorted(formas)


def test_los_codigos_de_area_son_los_300_de_enacom() -> None:
    assert len(AREA_CODES) == 300
    assert {len(area) for area in AREA_CODES} == {2, 3, 4}
