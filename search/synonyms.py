"""Domain dictionaries and synonym mappings for genres, themes, tropes, settings, and character traits."""

GENRE_SYNONYMS = {
    "fantasy": ["fantasy", "fantasies", "magical", "magic", "sword and sorcery", "epic fantasy", "high fantasy"],
    "dark fantasy": ["dark fantasy", "grimdark", "darker", "dark magic", "dark academia", "cursed"],
    "science fiction": ["science fiction", "sci fi", "scifi", "sf", "speculative", "futuristic"],
    "dystopian": ["dystopian", "dystopia", "apocalyptic", "post apocalyptic", "apocalypse", "totalitarian", "survival"],
    "romance": ["romance", "romantic", "love story", "love", "dating", "romcom"],
    "dark romance": ["dark romance", "gothic romance"],
    "mystery": ["mystery", "mysteries", "whodunit", "detective", "sleuth", "crime", "investigation"],
    "cozy mystery": ["cozy mystery", "cozy", "amateur sleuth"],
    "thriller": ["thriller", "suspense", "psychological thriller", "espionage"],
    "horror": ["horror", "gothic", "scary", "supernatural dread", "monster", "vampire", "zombie"],
    "historical fiction": ["historical fiction", "historical", "period drama", "regency", "victorian", "revolution"],
    "contemporary": ["contemporary", "modern", "slice of life", "realistic"],
    "young adult": ["young adult", "ya", "teen", "coming of age", "boarding school"],
    "paranormal": ["paranormal", "supernatural", "faerie", "fae", "ghosts"],
    "memoir": ["memoir", "autobiography", "personal essays", "nature writing"],
    "biography": ["biography", "biographies", "life story"],
    "self help": ["self help", "personal development", "psychology", "mindfulness", "decision making"],
    "classics": ["classics", "classic", "classic literature", "literary heritage"],
    "adventure": ["adventure", "quest", "journey", "expedition", "epic"],
    "magical realism": ["magical realism", "fable", "allegory"],
    "non fiction": ["non fiction", "nonfiction", "history", "science", "philosophy", "anthropology", "cosmology"],
}

THEME_SYNONYMS = {
    "artificial intelligence": ["artificial intelligence", "ai", "robot", "robots", "robotics", "android", "machine learning"],
    "consciousness": ["consciousness", "sentience", "mind", "humanity", "soul", "self awareness"],
    "political intrigue": ["political intrigue", "court intrigue", "politics", "power struggle", "diplomacy", "scheming"],
    "betrayal": ["betrayal", "treachery", "backstabbing", "deception", "double cross"],
    "comedy": ["comedy", "comedic", "humor", "humour", "funny", "satire", "witty", "sarcastic", "absurdity"],
    "apocalyptic": ["apocalyptic", "apocalypse", "end of the world", "outbreak", "collapse", "zombie outbreak"],
    "war": ["war", "military", "battle", "conflict", "rebellion", "revolution"],
    "friendship": ["friendship", "camaraderie", "loyalty", "found family"],
    "justice": ["justice", "conscience", "moral courage", "trial", "law"],
    "surveillance": ["surveillance", "big brother", "authoritarian", "censorship", "propaganda"],
    "ambition": ["ambition", "obsession", "power", "greed"],
    "grief": ["grief", "loss", "trauma", "mourning", "healing"],
    "nature": ["nature", "wilderness", "solitude", "woodland", "seasons"],
    "philosophy": ["philosophy", "stoicism", "virtue", "wisdom", "mindfulness", "ethics"],
    "magic": ["magic", "sorcery", "wizardry", "spells", "enchantment", "shamanic"],
}

TROPE_SYNONYMS = {
    "slow burn": ["slow burn", "slowburn", "gradual romance"],
    "enemies to lovers": ["enemies to lovers", "rivals to lovers", "hate to love", "banter"],
    "morally grey": ["morally grey", "morally gray", "antihero", "anti hero", "ruthless", "complex protagonist", "prickly"],
    "found family": ["found family", "misfit group", "chosen family"],
    "chosen one": ["chosen one", "prophecy", "destined"],
    "dark academia": ["dark academia", "academic", "cursed school", "magic school", "boarding school"],
    "locked room": ["locked room", "isolated island", "closed circle"],
    "fake dating": ["fake dating", "fake relationship", "marriage of convenience"],
    "coming of age": ["coming of age", "growing up", "bildungsroman"],
    "reluctant hero": ["reluctant hero", "unlikely hero"],
}

SETTING_SYNONYMS = {
    "high school": ["high school", "secondary school", "teen school", "detention", "campus"],
    "magic school": ["magic school", "magical boarding school", "wizard school", "academy", "military academy"],
    "regency england": ["regency", "regency england", "hertfordshire"],
    "victorian england": ["victorian", "victorian england", "manor", "thornfield"],
    "small town": ["small town", "village", "countryside", "rural"],
    "isolated island": ["isolated island", "island mansion", "island"],
    "near future": ["near future", "future city", "futuristic"],
    "faerie court": ["faerie", "faerie court", "royal palace", "court"],
}

CHARACTER_SYNONYMS = {
    "female protagonist": [
        "female protagonist",
        "female protagonists",
        "female lead",
        "heroine",
        "woman protagonist",
        "girl protagonist",
        "strong female lead",
        "female scientist",
    ],
    "morally grey": [
        "morally grey",
        "morally gray",
        "morally grey female",
        "ruthless",
        "cunning",
        "antihero",
        "prickly heroine",
    ],
    "orphan": ["orphan", "orphaned", "war orphan"],
    "detective": ["detective", "investigator", "sleuth"],
    "wizard": ["wizard", "sorceress", "witch", "mage"],
    "android": ["android", "ai", "artificial friend", "robot"],
}

EXCLUSION_PATTERNS = ("without", "no", "not", "except", "excluding", "minus", "avoid")

SIMILARITY_CUES = ("similar to", "like", "reminds me of", "comparable to", "in the style of")

DARKER_MODIFIERS = ("darker", "dark", "gritty", "grittier", "grimdark", "mature", "bleak", "edgier")
LIGHTER_MODIFIERS = ("lighter", "cozy", "funny", "comedic", "hopeful", "wholesome")
