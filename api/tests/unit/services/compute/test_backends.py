"""Every backend satisfies the ``ComputeBackend`` Protocol.

``get_backend`` hands the service, the reaper and the pricing code an object they call
methods on. ``pricing`` swallows exceptions so an unreachable platform narrows the
dialog instead of breaking it, which means a backend missing a method does not fail --
it logs a traceback on every request. Checking each real backend here is what turns
that into a failing test.
"""

import pytest

from api.services.compute.backends import ComputeBackend, NullBackend, get_backend


@pytest.mark.parametrize("provider", ["null", "docker", "azure_aci"])
def test_every_provider_returns_a_backend_with_the_whole_surface(provider):
    assert isinstance(get_backend(provider), ComputeBackend)


def test_a_backend_missing_a_method_does_not_satisfy_the_protocol():
    """Guards the check above against passing vacuously."""

    class Incomplete(NullBackend):
        pricing_currency = None

    assert not isinstance(Incomplete(), ComputeBackend)
