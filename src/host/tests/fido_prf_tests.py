"""Independent CTAP interoperability through the HID adapter and encrypted SD."""
import hashlib
import sys
from fido2.ctap import CtapError
from fido2.ctap2 import Ctap2, ClientPin
from fido2.ctap2.pin import PinProtocolV1, PinProtocolV2
from fido_engine_reference_tests import Device, rejected


def digest(data):
    return hashlib.sha256(data).digest()


def exercise(dev):
    ctap = Ctap2(dev)
    assert {"hmac-secret", "hmac-secret-mc"}.issubset(ctap.info.extensions)
    rp = "prf.example"
    challenge = digest(b"PRF test")
    salts = [digest(b"WebAuthn PRF\x00" + text) for text in (b"first", b"second")]

    def exchange(protocol, values):
        key = ctap.client_pin(protocol.VERSION, ClientPin.CMD.GET_KEY_AGREEMENT)[ClientPin.RESULT.KEY_AGREEMENT]
        public, secret = protocol.encapsulate(key)
        encrypted = protocol.encrypt(secret, b"".join(values))
        request = {1: public, 2: encrypted, 3: protocol.authenticate(secret, encrypted)}
        if protocol.VERSION != 1:
            request[4] = protocol.VERSION
        return request, secret

    def evaluate(cred, protocol, values, change=None, up=True):
        request, secret = exchange(protocol, values)
        if change:
            change(request)
        result = ctap.get_assertion(rp, challenge,
            allow_list=[{"type": "public-key", "id": cred.credential_id}],
            extensions={"hmac-secret": request}, options={"uv": True, "up": up})
        assert dev.exchange("last-approval") == "PRF SIGN IN " + rp
        assert result.auth_data.is_user_present() and result.auth_data.is_user_verified()
        cred.public_key.verify(bytes(result.auth_data) + challenge, result.signature)
        out = protocol.decrypt(secret, result.auth_data.extensions["hmac-secret"])
        assert len(out) == 32 * len(values)
        return out

    def create(resident, user, ext):
        return ctap.make_credential(challenge, {"id": rp}, {"id": user, "name": user.decode()},
            [{"type": "public-key", "alg": -7}], options={"rk": resident, "uv": True}, extensions=ext)

    malformed, _ = exchange(PinProtocolV1(), salts[:1])
    with rejected(CtapError.ERR.MISSING_PARAMETER):
        create(True, b"missing", {"hmac-secret-mc": malformed})

    results = {}
    discoverable = {}
    for resident, protocol, during_create, user in (
            (False, PinProtocolV2(), False, b"plain"),
            (False, PinProtocolV1(), True, b"portable-id"),
            (True, PinProtocolV1(), True, b"alice"),
            (True, PinProtocolV2(), True, b"bob")):
        ext = {"hmac-secret": True}
        if during_create:
            request, secret = exchange(protocol, salts)
            ext["hmac-secret-mc"] = request
        make = create(resident, user, ext)
        assert dev.exchange("last-approval") == ("PRF " if during_create else "") + "REGISTER " + rp
        assert not int(make.auth_data.flags) & 0x18  # Device-bound, no BE/BS.
        cred = make.auth_data.credential_data
        cred.public_key.verify(bytes(make.auth_data) + challenge, make.att_stmt["sig"])
        assert make.auth_data.extensions["hmac-secret"] is True
        both = evaluate(cred, protocol, salts)
        if during_create:
            assert protocol.decrypt(secret, make.auth_data.extensions["hmac-secret-mc"]) == both
        assert both[:32] != both[32:] and both not in results.values()
        results[cred.credential_id] = both
        if resident:
            discoverable[cred.credential_id] = cred
        dev.control("reopen")
        ctap = Ctap2(dev)
        assert evaluate(cred, PinProtocolV1(), salts[:1]) == both[:32]
        assert evaluate(cred, PinProtocolV2(), salts[1:]) == both[32:]
        for p in (PinProtocolV1(), PinProtocolV2()):
            with rejected(CtapError.ERR.PIN_AUTH_INVALID):
                evaluate(cred, p, salts, lambda r: r.update({3: bytes(len(r[3]))}))
            with rejected(CtapError.ERR.INVALID_PARAMETER):
                evaluate(cred, p, salts, lambda r: r.update({2: r[2][1:]}))
            with rejected(CtapError.ERR.PIN_AUTH_INVALID):
                evaluate(cred, p, salts, lambda r: r.update({3: r[3][1:]}))
            with rejected(CtapError.ERR.INVALID_PARAMETER):
                evaluate(cred, p, salts, lambda r: r[1].update({-1: 2}))
            with rejected(CtapError.ERR.UNSUPPORTED_OPTION):
                evaluate(cred, p, salts, up=False)
        dev.control("deny")
        with rejected(CtapError.ERR.OPERATION_DENIED):
            evaluate(cred, protocol, salts)
        dev.control("allow")

    # Both discoverable accounts must keep their own PRF across a vault
    # credential change, including the GetNextAssertion continuation.
    dev.control("change-unlock")
    ctap = Ctap2(dev)
    protocol = PinProtocolV2()
    request, secret = exchange(protocol, salts)
    first = ctap.get_assertion(rp, challenge, extensions={"hmac-secret": request}, options={"uv": True})
    assert first.number_of_credentials == 2
    for assertion in (first, ctap.get_next_assertion()):
        cid = assertion.credential["id"]
        discoverable.pop(cid).public_key.verify(bytes(assertion.auth_data) + challenge, assertion.signature)
        assert protocol.decrypt(secret, assertion.auth_data.extensions["hmac-secret"]) == results[cid]
    assert not discoverable


if __name__ == "__main__":
    device = Device(sys.argv[1])
    try:
        exercise(device)
    finally:
        device.close()
