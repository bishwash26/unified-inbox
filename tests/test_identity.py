from app.identity.extract import extract_all
from app.identity.normalize import normalize_email, normalize_name, normalize_phone
from app.identity.pipeline import body_identifiers, handle_identifiers, profile_identifiers
from app.identity.resolver import ContactRecord, Decisions, ResolverConfig, resolve
from app.identity.similarity import name_similarity


def test_phone_formats_normalise_to_e164():
    for raw in ["+91 98123 45678", "098123 45678", "9812345678", "+91-981-234-5678", "(+91) 9812345678", "0091 9812345678"]:
        assert normalize_phone(raw) == "+919812345678", raw
    assert normalize_phone("12345") == ""


def test_gmail_dots_and_tags_ignored():
    assert normalize_email("Rahul.Sharma+hotel@GMail.com") == "rahulsharma@gmail.com"
    assert normalize_email("a.b+x@acme.co") == "a.b@acme.co"


def test_names_strip_titles_and_nicknames():
    assert normalize_name("Mr. Bob  Smith") == "robert smith"
    assert normalize_name("José Álvarez") == "jose alvarez"


def test_name_similarity_rules():
    assert name_similarity("rahul sharma", "rahul sharma") == 1.0
    assert name_similarity("rahul", "rahul sharma") > 0.8
    assert name_similarity("r sharma", "rahul sharma") >= 0.88
    assert name_similarity("rahul sharma", "rahul verma") <= 0.7
    assert name_similarity("manish bose", "mnaish bose") >= 0.88


def test_extracts_ids_and_flags_third_party_numbers():
    found = extract_all("Hi, this is Rahul Sharma. Booking ref BK-482913. Call me on 98123 45678 or my wife on +91 99887 76655")
    kinds = {(f.kind, f.value, f.third_party) for f in found}
    assert ("phone", "+919812345678", False) in kinds
    assert ("phone", "+919988776655", True) in kinds
    assert ("booking", "BK482913", False) in kinds
    assert ("name", "rahul sharma", False) in kinds


def _c(cid, channel, handle=None, name=None, body=""):
    ids = (handle_identifiers(channel, handle) if handle else []) + profile_identifiers(name) + body_identifiers(body)
    return ContactRecord(cid, channel, {i.value for i in ids if i.kind == "name"}, ids)


def test_same_phone_on_two_channels_links():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Priya"), _c(2, "phone", "098123 45678")])
    assert res.clusters == [[1, 2]]
    assert res.links[0].kind == "exact"


def test_number_mentioned_in_email_links_when_names_agree():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Priya Sharma"),
                   _c(2, "email", "p.sharma@gmail.com", "Priya Sharma", "My WhatsApp is 98123 45678")])
    assert [1, 2] in res.clusters


def test_number_mentioned_with_different_name_goes_to_review():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Priya Sharma"),
                   _c(2, "email", "amit@acme.co", "Amit Verma", "Reach me on 98123 45678")])
    assert res.clusters == [[1], [2]]
    assert len(res.reviews) == 1


def test_relatives_number_never_links():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Rahul Sharma"),
                   _c(2, "whatsapp", "+919988776655", "Anita Sharma", "If I don't answer call my husband on 98123 45678")])
    assert res.clusters == [[1], [2]]
    assert res.reviews == []


def test_same_name_alone_goes_to_review_not_merge():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Vikram Singh"), _c(2, "webchat", None, "Vikram Singh")])
    assert res.clusters == [[1], [2]]
    assert res.reviews and 0.5 <= res.reviews[0].score < 0.97


def test_same_name_and_booking_auto_links():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Vikram Singh"),
                   _c(2, "webchat", None, "Vikram Singh", "Reservation #BK-123456")
                   , _c(3, "email", "v@acme.co", "Vikram Singh", "booking BK-123456")])
    assert [2, 3] in res.clusters  # name + booking: automatic
    assert [1] in res.clusters and res.reviews  # name only: staff decide


def test_family_sharing_booking_stays_separate():
    res = resolve([_c(1, "whatsapp", "+919812345678", "Rahul Sharma", "booking BK-123456"),
                   _c(2, "whatsapp", "+919988776655", "Anita Sharma", "booking BK-123456")])
    assert res.clusters == [[1], [2]]


def test_staff_decisions_override():
    contacts = [_c(1, "whatsapp", "+919812345678", "Vikram Singh"), _c(2, "webchat", None, "Vikram Singh")]
    assert resolve(contacts, Decisions(same={(1, 2)})).clusters == [[1, 2]]
    # "different" blocks even an exact phone match
    contacts = [_c(1, "whatsapp", "+919812345678", "Priya"), _c(2, "phone", "098123 45678")]
    res = resolve(contacts, Decisions(different={(1, 2)}))
    assert res.clusters == [[1], [2]] and res.reviews == []


def test_shared_line_does_not_link():
    contacts = [_c(i, "phone", "+919812345678" if i == 1 else None, f"Guest{i} Name{i}", "call 98123 45678") for i in range(1, 9)]
    res = resolve(contacts, config=ResolverConfig(hub_limit=6))
    assert all(len(c) == 1 for c in res.clusters)
