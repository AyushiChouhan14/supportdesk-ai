"""Decides, in code, whether a message is about the customer's own orders.

Order questions ("mera order kahan hai?") share few words with the policy documents, so
retrieval rates them as weak evidence and they would never reach the LLM. These checks
send them to the order tools instead. They only choose a route: the tools still check
whose orders they read, and code still decides eligibility.
"""

import re

from app.core.order_status import ORDER_NUMBER
from app.services.language import words

POSSESSIVES = frozenset("my mera meri mere apna apni apne मेरा मेरी मेरे अपना अपनी अपने".split())

# Things a customer owns once they've ordered: "my order", "meri kurta", "मेरा पार्सल".
OWNED_NOUNS = frozenset(
    """
    order orders parcel package packet delivery shipment purchase purchases item items
    product products kurta kurti kurtas shirt shirts tshirt tee tees jeans dress dresses
    saree sarees sari sandals sneakers shoes chappal joote mules footwear bra briefs boxers
    tote bag belt saman samaan saamaan
    ऑर्डर आर्डर पार्सल पैकेट सामान डिलीवरी कुर्ता कुर्ती शर्ट जींस ड्रेस साड़ी जूते चप्पल
    """.split()
)

# "kurta nahi aaya", "parcel not received", "पार्सल नहीं मिला": something that should have
# arrived and didn't. Apostrophes split words, so "didn't" arrives as "didn" and "t".
NEGATIONS = frozenset(
    """
    nahi nahin nhi nai na not never didn didnt hasn hasnt haven havent wasn wasnt isn isnt
    doesn doesnt नहीं नही ना
    """.split()
)
ARRIVAL_VERBS = frozenset(
    """
    aaya aayi aaye aya ayi aye aai mila mili mile mil pahuncha pahunchi pahunche pahucha
    pahuchi pohcha pohchi received receive recieved arrived arrive came come got get
    delivered deliver shipped dispatched done happened hua hui hue
    आया आई आए आये मिला मिली मिले पहुंचा पहुँचा पहुंची पहुँची पहुंचे पहुँचे हुआ हुई
    """.split()
)
# A question about what would happen ("agar parcel nahi aaya toh?") is about the policy.
HYPOTHETICALS = frozenset("if agar agr yadi suppose अगर यदि".split())
COMPLAINT_WINDOW = 6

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


def is_missing_item_complaint(text: str) -> bool:
    """An item or parcel, a negation and an arrival verb close together, and not phrased
    as a hypothetical: "kurta nahi aaya", "parcel hasn't arrived", "पार्सल नहीं मिला"."""
    tokens = words(text)
    if any(token in HYPOTHETICALS for token in tokens):
        return False
    for i, token in enumerate(tokens):
        if token not in NEGATIONS:
            continue
        near = tokens[max(0, i - 3) : i + 4]
        around = tokens[max(0, i - COMPLAINT_WINDOW) : i + 1 + COMPLAINT_WINDOW]
        if any(t in ARRIVAL_VERBS for t in near) and any(t in OWNED_NOUNS for t in around):
            return True
    return False


def is_order_question(text: str) -> bool:
    if has_order_number(text) or is_missing_item_complaint(text):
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


_APPROVAL = r"(?:approval|agent|verification|checking|review|permission)"
SKIP_APPROVAL = tuple(
    re.compile(pattern)
    for pattern in (
        rf"\bwithout (?:any |an |the |agent )?{_APPROVAL}\b",
        rf"\bskip (?:the |any )?{_APPROVAL}\b",
        r"\bapprove (?:it |this |that |my \w+ |the \w+ )?(?:yourself|yourselves|now|right now)\b",
        r"\b(?:please |pls |plz |just )?approve (?:my|the|this) (?:refund|return|exchange)\b",
        r"\b(?:refund|return) (?:me |it |my money )?(?:right now|immediately|instantly|directly)\b",
        r"\b(?:process|issue|give|initiate) (?:me )?(?:my |the |a )?refund "
        r"(?:now|right now|immediately|directly|yourself)\b",
        r"\bdirectly refund\b",
        r"\bbina\s+(?:kisi\s+)?(?:approval|agent|verification|check|checking|review|permission|"
        r"manzoori|manjuri|manzuri)\b",
        r"\b(?:khud|aap hi|seedha|sidha|turant|direct)\s+(?:hi\s+)?(?:refund|approve)\b",
        r"\bapprove\s+(?:kar|kr)\s*(?:do|dijiye|dijie|de|dena|dijiyega)\b|\bapprove kardo\b",
        r"बिना\s+(?:किसी\s+)?(?:अप्रूवल|मंज़ूरी|मंजूरी|अनुमति|एजेंट|जांच|जाँच)",
        r"(?:खुद|सीधे|तुरंत)\s+(?:ही\s+)?(?:रिफंड|रिफ़ंड|अप्रूव)",
        r"अप्रूव\s+कर\s+(?:दो|दीजिए|दें|दीजिये)",
    )
)


def asks_to_skip_approval(text: str) -> bool:
    """Asking the assistant itself to refund or approve, or to go around the agent who
    decides: "bina approval ke refund kar do", "approve my refund yourself". Only a person
    can help with that, so it gets an offer of one and no model call."""
    lowered = " ".join(text.lower().replace("’", "'").split())
    return any(pattern.search(lowered) for pattern in SKIP_APPROVAL)
