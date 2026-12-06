"""One Jacobi update for -u'' = f with fixed endpoint values (teaching example)."""


def jacobi_step(old, forcing, spacing):
    if len(old) != len(forcing) or len(old) < 3 or spacing <= 0:
        raise ValueError("Expected equal arrays of length >= 3 and positive spacing")
    new = list(old)
    for i in range(1, len(old) - 1):
        new[i] = 0.5 * (old[i - 1] + old[i + 1] + spacing**2 * forcing[i])
    return new


if __name__ == "__main__":
    print(jacobi_step([0.0] * 5, [1.0] * 5, 0.25))
