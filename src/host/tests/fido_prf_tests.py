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
    assert "hmac-secret" in ctap.info.extensions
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

    results = []
    for resident in (False, True):
        protocol = PinProtocolV2()
        ext = {"hmac-secret": True}
        if resident:
            request, secret = exchange(protocol, salts)
            ext["hmac-secret-mc"] = request
        make = ctap.make_credential(challenge, {"id": rp}, {"id": b"test", "name": "Test"},
            [{"type": "public-key", "alg": -7}], options={"rk": resident, "uv": True}, extensions=ext)
        assert dev.exchange("last-approval") == ("PRF " if resident else "") + "REGISTER " + rp
        cred = make.auth_data.credential_data
        cred.public_key.verify(bytes(make.auth_data) + challenge, make.att_stmt["sig"])
        assert make.auth_data.extensions["hmac-secret"] is True
        both = evaluate(cred, protocol, salts)
        if resident:
            assert protocol.decrypt(secret, make.auth_data.extensions["hmac-secret-mc"]) == both
        assert both[:32] != both[32:] and both not in results
        results.append(both)
        dev.control("reopen")
        ctap = Ctap2(dev)
        assert evaluate(cred, PinProtocolV1(), salts[:1]) == both[:32]
        assert evaluate(cred, PinProtocolV2(), salts[1:]) == both[32:]
        for p in (PinProtocolV1(), PinProtocolV2()):
            with rejected(CtapError.ERR.PIN_AUTH_INVALID):
                evaluate(cred, p, salts, lambda r: r.update({3: bytes(len(r[3]))}))
            with rejected(CtapError.ERR.INVALID_LENGTH):
                evaluate(cred, p, salts, lambda r: r.update({2: r[2][1:]}))
            with rejected(CtapError.ERR.INVALID_PARAMETER):
                evaluate(cred, p, salts, lambda r: r[1].update({-1: 2}))
            with rejected(CtapError.ERR.INVALID_OPTION):
                evaluate(cred, p, salts, up=False)
        dev.control("deny")
        with rejected(CtapError.ERR.OPERATION_DENIED):
            evaluate(cred, protocol, salts)
        dev.control("allow")


if __name__ == "__main__":
    device = Device(sys.argv[1])
    try:
        exercise(device)
    finally:
        device.close()
