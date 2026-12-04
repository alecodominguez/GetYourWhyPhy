# locations.py

CAMPUS_BUILDINGS = [
    "Abrams", "Administration", "AME", "Apache", "Art and Museum of Art",
    "AHSC", "HSIB", "AHSC Library", "Arbol de la Vida", "Arizona Stadium",
    "Arizona State Museum", "Babcock", "Bartlett", "Beal Center",
    "Bear Down Gym", "Bio-Sciences East", "Bio-Sciences West", "Speech",
    "Biomedical Research Lab", "Bookstore", "CAPLA",
    "CALS Greenhouse", "Centennial", "CESL", "Chavez", "CHRP",
    "Chemical Sciences", "Chemistry", "Cherry Ave. Garage",
    "Civil Engineering", "Cochise", "Coconino", "Colonia de la Paz",
    "Communications", "Computer Center", "Comstock", "Corleone Center",
    "Coronado", "DeConcini ENRB", "Douglass", "Drachman", "Drama",
    "ECE", "Education", "Education North (EDC)", "El Portal", "Eller Theater", "Engineering", "Epsilon Eta Rainwater Garden",
    "Flandrau", "Forbes", "Geronimo", "Gila", "Gittings", "Gould-Simpson",
    "Graham", "Greenlee", "Harshbarger", "Harvill", "Haury", "Herring",
    "Highland Commons", "Highland Ave. Garage", "Hillenbrand Stadium",
    "Hopi", "Huachuca", "Jefferson Gymnasium", "Jimenez Field",
    "Kaibab", "Keating", "Koffler", "Kuiper", "La Aldea", "Law", "Likins", "LSB",
    "Main Library", "Science & Engineering Library", "Life Sciences South",
    "Marshall", "Math", "Math East", "Maricopa", "Marley", "MLK",
    "McClelland", "McClelland Park", "McKale Memorial Center",
    "Medical Research", "Meinel", "Mines & Metallurgy", "Mirror Lab",
    "Modern Languages", "Mohave", "Music", "Navajo", "Nugent", "Nursing",
    "Old Main", "Pacheco ILC", "Park Ave. Garage", "Global Center", "PAS(Phys-Atmos Sciences)", "C.A.T.S.",
    "Pharmacy", "Pima", "Pinal", "Police", "Psychology", "Pueblo de la Cienega",
    "RLAS", "Robson Tennis Center", "Saguaro", "Sancet Stadium", "Santa Cruz",
    "SALT Center", "Schaefer", "Shantz", "Sierra", "Sixth St. Garage",
    "Environment and Natural Resources 2","Hillenbrand Aquatic Center",
    "Social Sciences", "Sonora", "Steward Observatory", "South Rec",
    "North REC", "Honors", "Cactus Grill", "85 North", "Slot Canyon Café", "Radicchio",
    "Student Union Memorial Center", "Tyndall Ave. Garage", "Udall Center",
    "UAMC", "Vet. Sci. & Microbiology", "Villa del Puente", "Visitor Center", "Yavapai", "Yuma",
    "Cole and Jeannie Davis Sports Center", "Nanofabrication Core Facility"
]

# mapping for common nicknames
ALIASES = {
    "sel": "Science & Engineering Library",
    "the sel": "Science & Engineering Library",
    "science library": "Science & Engineering Library",
    "scilib": "Science & Engineering Library",
    # South Rec was listed as "Student Recreation Center" until Dec 2026;
    # stored reports are renamed by migrations.py (v2), and old clients that
    # still send the long name land here.
    "student recreation center": "South Rec",
    "rec center": "South Rec",
    "the rec": "South Rec",
    "the union": "Student Union Memorial Center",
    "student unions": "Student Union Memorial Center",
    "student union": "Student Union Memorial Center",
    "union": "Student Union Memorial Center",
    "sumc": "Student Union Memorial Center",
    "enrb": "DeConcini ENRB",
    "enr2": "Environment and Natural Resources 2",
    "gould": "Gould-Simpson",
    "gs": "Gould-Simpson",
    "triathlon hq": "Hillenbrand Aquatic Center",
    "cats": "C.A.T.S.",
    "c.a.t.s.": "C.A.T.S.",
    "clements": "C.A.T.S.",
    "Ginny L. Clements Academic Center": "C.A.T.S.",
    "mckale": "McKale Memorial Center",
    "mckale center": "McKale Memorial Center",
    "edc": "Education North (EDC)",
    "education north": "Education North (EDC)",
    "engineering design center": "Education North (EDC)",
    "la paz": "Colonia de la Paz",
    "civil": "Civil Engineering",
    "Physics-Atmospheric Sciences Building": "PAS(Phys-Atmos Sciences)",
    "pas": "PAS(Phys-Atmos Sciences)",
    "Center for English as a Second Language": "CESL",
    "M Pacheco ILC": "Pacheco ILC",
    "M. Pacheco ILC": "Pacheco ILC",
    "Manuel Pacheco Integrated Learning Center": "Pacheco ILC",
    "ILC": "Pacheco ILC",
    "Health Sciences Innovation Building": "HSIB",
    "slhs": "Speech",
    "nfc": "Nanofabrication Core Facility",
    "nanofab": "Nanofabrication Core Facility",
    "fab": "Nanofabrication Core Facility",
    "nano fabrication": "Nanofabrication Core Facility",
    "nano fabrication center": "Nanofabrication Core Facility",
    "likins hall": "Likins",
    "likins residence hall": "Likins",
    "villa puente": "Villa del Puente",
    "vdp": "Villa del Puente",
    # Rain garden run by Epsilon Eta, next to the Civil Engineering building.
    "eta rainwater garden": "Epsilon Eta Rainwater Garden",
    "epsilon eta rain garden": "Epsilon Eta Rainwater Garden",
    "epsilon eta garden": "Epsilon Eta Rainwater Garden",
    "epsilon eta": "Epsilon Eta Rainwater Garden",
    "eta rain garden": "Epsilon Eta Rainwater Garden",
    "eta garden": "Epsilon Eta Rainwater Garden",
    "eta": "Epsilon Eta Rainwater Garden",
    "rainwater garden": "Epsilon Eta Rainwater Garden",
    "rain garden": "Epsilon Eta Rainwater Garden",
    "civil engineering garden": "Epsilon Eta Rainwater Garden",
    # The Park Student Union (PSU) is now the Global Center; stored reports
    # are renamed by migrations.py (v4), and old clients sending "PSU" land here.
    "psu": "Global Center",
    "park student union": "Global Center",
    "park union": "Global Center",
    "the global center": "Global Center",
    # CALA West and CALA East are one building: the College of Architecture,
    # Planning and Landscape Architecture (CAPLA). Stored reports under the
    # old names are merged by migrations.py (v8); old clients land here.
    "cala west": "CAPLA",
    "cala east": "CAPLA",
    "cala": "CAPLA",
    "cala building": "CAPLA",
    "capla building": "CAPLA",
    "college of architecture": "CAPLA",
    "college of architecture planning and landscape architecture": "CAPLA",
    "college of architecture, planning and landscape architecture": "CAPLA",
    "college of architecture, planning & landscape architecture": "CAPLA",
    "college of architecture planning & landscape architecture": "CAPLA",
    "college of architecture and landscape architecture": "CAPLA",
    "architecture": "CAPLA",
    "architecture building": "CAPLA",
    "school of architecture": "CAPLA",
    "landscape architecture": "CAPLA",
    "planning": "CAPLA",
    "arch": "CAPLA",
    "arch building": "CAPLA",
}


def aliases_by_building():
    """{official name: [nicknames]} for the website's building searches."""
    out = {}
    for nickname, official in ALIASES.items():
        out.setdefault(official, []).append(nickname)
    return out

def get_standard_name(name):
    """
    Normalizes input and checks both the official list AND the aliases.
    """
    # takes name above and standarizes it to avoid uppercase and special character differences
    clean_input = name.strip().lower().replace(" ", "").replace("-", "").replace(".", "")

    # iterate through the Aliases list
    # normalize the keys in the dictionary for comparison
    # if they match, return the OFFICIAL string from CAMPUS_BUILDINGS
    for nickname, official_name in ALIASES.items():
        clean_nickname = nickname.lower().replace(" ", "").replace("-", "").replace(".", "")
        if clean_input == clean_nickname:
            return official_name

    # iterate through the official list
    for building in CAMPUS_BUILDINGS:
        clean_building = building.lower().replace(" ", "").replace("-", "").replace(".", "")
        if clean_input == clean_building:
            return building
    # Fallback: a unique prefix of an official name ("student union" ->
    # "Student Union Memorial Center"). Only accepted when exactly one
    # building matches, so short/ambiguous input still gets rejected.
    if len(clean_input) >= 4:
        prefix_hits = [b for b in CAMPUS_BUILDINGS
                       if b.lower().replace(" ", "").replace("-", "").replace(".", "").startswith(clean_input)]
        if len(prefix_hits) == 1:
            return prefix_hits[0]

    # return None if no match is found (for WhyPhy.py)
    return None
