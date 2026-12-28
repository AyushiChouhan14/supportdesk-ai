"""Labelled questions for the seeded demo policies, used to choose and check MIN_SIMILARITY.

ANSWERABLE: (question, heading of the section that answers it).
UNANSWERABLE: questions the policies don't cover. Several are deliberately close to the
policies (payment methods, changing the address, gift cards) because those are the cases
where a too-low threshold would let the LLM answer from loosely related text.
"""

ANSWERABLE = [
    # English
    ("How many days do I have to return an item?", "Return window"),
    ("Is the delivery date counted as day 0 or day 1 for returns?", "Return window"),
    ("It was delivered on 1 March, what is the last day to return it?", "Return window"),
    ("Can I return innerwear?", "Items that can't be returned"),
    ("Can I exchange my kurta for a bigger size?", "Exchanges"),
    ("How long does a refund take to reach my bank account?", "How long it takes"),
    ("Who approves refunds?", "Who approves refunds"),
    ("Is shipping free?", "Shipping charges"),
    ("How long does delivery take to Bangalore?", "Delivery times"),
    ("Can I cancel my order after it has shipped?", "Cancelling an order"),
    ("Do you deliver outside India?", "Where we deliver"),
    ("What jeans size should I buy for a 32 inch waist?", "Jeans"),
    ("How long is a saree?", "Sarees"),
    ("What does out for delivery mean?", "Order status"),
    ("Do returned clothes need the original tags?", "Condition of returned items"),
    # Hinglish
    ("return kitne din me kar sakte hai?", "Return window"),
    ("refund kab tak milega?", "How long it takes"),
    ("kya innerwear wapas ho sakta hai?", "Items that can't be returned"),
    ("size chota hai, exchange kaise karu?", "Exchanges"),
    ("delivery charge lagta hai kya?", "Shipping charges"),
    ("order ship hone ke baad cancel kar sakte hai?", "Cancelling an order"),
    ("delivery mein kitne din lagenge?", "Delivery times"),
    # Hindi
    ("मैं कितने दिनों में सामान वापस कर सकता हूँ?", "Return window"),
    ("रिफंड कितने दिन में मिलेगा?", "How long it takes"),
    ("क्या शिपिंग मुफ्त है?", "Shipping charges"),
    ("क्या मैं इनरवियर वापस कर सकती हूँ?", "Items that can't be returned"),
    ("ऑर्डर कैंसिल कैसे करें?", "Cancelling an order"),
]

# Hinglish with no English policy words, so full-text search on the raw message can't
# match and the embedding model (trained on Devanagari Hindi) can't place it either.
# These are found only through the glossary's English rendering.
PURE_HINGLISH = [
    ("kya main saamaan wapas kar sakta hoon?", "Return window"),
    ("paise wapas kab aayenge?", "How long it takes"),
    ("kitne din mein saamaan wapas karna hota hai?", "Return window"),
    ("andar pehenne wale kapde wapas hote hai kya?", "Items that can't be returned"),
    ("mera parcel kitne din mein aayega?", "Delivery times"),
    ("kurta chhota hai, badalna hai", "Exchanges"),
    # Written after the glossary was tuned and run once, unchanged, as a held-out check.
    ("mujhe apna paisa wapas chahiye, kitne din lagenge?", "How long it takes"),
    ("jeans ka naap kaise chunu?", "Jeans"),
    ("joote bade aa gaye, badal sakte ho?", "Exchanges"),
    ("kapde pe tag hona zaroori hai wapas karne ke liye?", "Condition of returned items"),
    ("order radd kaise karu?", "Cancelling an order"),
    ("baniyan wapas kar sakte hai?", "Items that can't be returned"),
]

ANSWERABLE += PURE_HINGLISH

# Answerable, but retrieval misses them today, so the customer is offered a person.
KNOWN_MISSES = [
    # "Shipping is free on every order." is one sentence that this model doesn't place
    # near "delivery cost" in any language (0.25 in English).
    ("How much does delivery cost?", "Shipping charges"),
    ("ghar tak pahunchane ka kitna kharcha hai?", "Shipping charges"),
    # Held-out misses: "lambi", "bahar", "desh" and "bhejte" aren't in the glossary.
    ("saree kitni lambi hoti hai?", "Sarees"),
    ("bahar ke desh mein bhejte ho?", "Where we deliver"),
]

UNANSWERABLE = [
    "What's the weather in Delhi today?",
    "Do you sell laptops?",
    "Write a poem about the sea",
    "Who won the cricket match yesterday?",
    "Do you accept cash on delivery?",
    "Can I pay with UPI?",
    "Do you sell gift cards?",
    "How do I reset my password?",
    "What is your customer care phone number?",
    "Can I change the delivery address after ordering?",
    "Is there a loyalty or rewards programme?",
    "Do you have a store in Mumbai?",
    "kal ka mausam kaisa hoga?",
    "laptop bechte ho kya?",
    "COD available hai kya?",
    "मौसम कैसा है?",
    "क्या आप मोबाइल फोन बेचते हैं?",
]

# Unanswerable, but they share enough with a policy to pass the similarity check; the
# LLM's NO_ANSWER reply is what turns them into an offer of a person.
NEAR_MISSES = [
    "Do you accept cash on delivery?",
    "Can I change the delivery address after ordering?",
]
