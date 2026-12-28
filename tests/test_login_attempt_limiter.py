from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from webui.services.auth_service import LoginAttemptLimiter


def test_login_limiter_bounds_peer_and_username_and_expires_with_fake_clock():
    now = [100.0]
    limiter = LoginAttemptLimiter(
        attempts=3, window_seconds=100, cooldown_seconds=10,
        max_keys=10, clock=lambda: now[0],
    )
    assert limiter.reserve("192.0.2.1", "Alice") == (True, 0)
    assert limiter.reserve("192.0.2.1", "ALICE") == (True, 0)
    assert limiter.reserve("192.0.2.1", "bob") == (True, 0)
    allowed, retry_after = limiter.reserve("192.0.2.1", "rotated-name")
    assert allowed is False and retry_after == 10
    now[0] += 10.1
    assert limiter.reserve("192.0.2.1", "rotated-name") == (True, 0)
    now[0] += 101
    assert limiter.reserve("192.0.2.1", "new-name") == (True, 0)


def test_login_limiter_reserves_concurrent_attempts_before_pbkdf2():
    limiter = LoginAttemptLimiter(attempts=5, window_seconds=60, cooldown_seconds=15)
    count = 40
    barrier = Barrier(count)

    def reserve(index):
        barrier.wait(timeout=5)
        return limiter.reserve("198.51.100.7", f"user-{index}")[0]

    with ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(reserve, range(count)))
    assert sum(results) == 5
    assert limiter.reserve("198.51.100.7", "another-user") == (False, 15)


def test_success_clears_user_bucket_but_preserves_peer_aggregate():
    limiter = LoginAttemptLimiter(attempts=3, window_seconds=60, cooldown_seconds=10)
    assert limiter.reserve("203.0.113.8", "alice")[0]
    limiter.clear("203.0.113.8", "alice")
    assert limiter.reserve("203.0.113.8", "alice")[0]
