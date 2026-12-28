"""Decides, in code, whether a message is about the customer's own orders.

Order questions ("mera order kahan hai?") share few words with the policy documents, so
retrieval rates them as weak evidence and they would never reach the LLM. These checks
send them to the order tools instead. They only choose a route: the tools still check
whose orders they read, and code still decides eligibility.
"""

from app.core.order_status import ORDER_NUMBER
from app.services.language import words

POSSESSIVES = frozenset("my mera meri mere apna apni apne मेरा मेरी मेरे अपना अपनी अपने".split())

# Things a customer owns once they've ordered: "my order", "meri kurta", "मेरा पार्सल".
OWNED_NOUNS = frozenset(
    """
    order orders parcel package delivery shipment purchase purchases item items product
    products kurta kurtas shirt shirts tshirt tee tees jeans dress dresses saree sarees
    sari sandals sneakers shoes mules footwear bra briefs boxers tote bag belt saman samaan
    saamaan ऑर्डर आर्डर पार्सल सामान
    """.split()
)

# Nouns that make "where / when / status" about a specific shipment: "order kahan hai",
# "when will the parcel come". Not "delivery", which also starts shipping-policy questions.
SHIPMENT_NOUNS = frozenset("order orders parcel package shipment ऑर्डर आर्डर पार्सल".split())
WHERE_WHEN = frozenset(
    "where when status track tracking kahan kaha kidhar kab abhi tak कहाँ कहां कब".split()
)
NEAR = 3

PHRASES = (
    "i ordered",
    "i bought",
    "i purchased",
    "i have ordered",
    "maine order",
    "maine kharida",
    "maine mangaya",
    "maine mangwaya",
    "मैंने ऑर्डर",
    "मैंने खरीदा",
)

FOLLOW_UP_MAX_WORDS = 5

# Words that point back at something said earlier: "and for this one?", "aur iska?".
REFERENCES = frozenset(
    """
    this that it its these those same one other another former latter
    iska iske iski isko ise uska uske uski usko use ye yeh wo woh vo wala wali wale dusra
    dusre doosra इसका इसके इसकी इसको इसे उसका उसके उसकी उसको उसे ये यह वो वह वाला वाली दूसरा
    """.split()
)


def has_order_number(text: str) -> bool:
    return ORDER_NUMBER.search(text) is not None


def is_order_question(text: str) -> bool:
    if has_order_number(text):
        return True
    tokens = words(text)
    for i, token in enumerate(tokens):
        if token in POSSESSIVES and any(t in OWNED_NOUNS for t in tokens[i + 1 : i + 1 + NEAR]):
            return True
        if token in SHIPMENT_NOUNS:
            window = tokens[max(0, i - NEAR) : i + 1 + NEAR]
            if any(t in WHERE_WHEN for t in window):
                return True
    joined = " ".join(tokens)
    return any(f" {phrase} " in f" {joined} " for phrase in PHRASES)


def is_follow_up(text: str) -> bool:
    """A message that only makes sense with the previous turn: it points back ("and this
    one?", "aur iska?") or is too short to stand alone ("kab tak aayega?")."""
    tokens = words(text)
    return (
        has_order_number(text)
        or len(tokens) <= FOLLOW_UP_MAX_WORDS
        or any(token in REFERENCES for token in tokens)
    )
