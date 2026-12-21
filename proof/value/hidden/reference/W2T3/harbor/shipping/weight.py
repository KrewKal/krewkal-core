import math


def chargeable_weight_g(weight_g, dims_cm):
    l, w, h = dims_cm
    dim = l * w * h * 1000 / 5000
    return int(math.ceil(max(weight_g, dim) / 500) * 500)
