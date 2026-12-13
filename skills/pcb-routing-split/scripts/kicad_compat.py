"""KiCad 10 имеет перегрузку GetWidth() у PCB_VIA, но она вызывает wxASSERT."""


def via_width(via, layer=None):
    """Диаметр в единицах KiCad. Без аргумента слоя вызываем только старый API."""
    if layer is None:
        layer = via.TopLayer()
    try:
        return via.GetWidth(layer)
    except TypeError:
        # В старых версиях SWIG отвергает лишний аргумент до вызова C++.
        return via.GetWidth()


def set_via_width(via, width, layer):
    try:
        via.SetWidth(layer, width)
    except TypeError:
        via.SetWidth(width)


def matches_class(name, classes):
    """KiCad 10 может вернуть 'ADC_INPUT,Default' для одной цепи."""
    return name in classes or any(c.strip() in classes for c in name.split(",") if c.strip())
