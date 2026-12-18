import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

INPUT_FILE = Path("sources/all_paste.txt")
GEO_CACHE_FILE = Path("sources/geo_cache.json")
OUTPUT_MERGED = Path("sources/channels_raw.json")
OUTPUT_DUPLICATES = Path("sources/duplicates.json")
OUTPUT_BY_LANG_DIR = Path("sources/by_language")

# மாவட்டம் இல்லாத பொதுச் சேனல்களுக்கான பெயர் ("General" அல்லது "பொது")
GENERAL_REGION_LABEL = "General"

# True என்றால் ஒரே பெயரில் வரும் வெவ்வேறு லிங்குகளையும் டூப்ளிகேட்டாகப் பிரிக்கும்
MERGE_SAME_NAME_DIFFERENT_URL = False

# ஒரு ரன்னில் அதிகபட்சம் எத்தனை புதிய ஊர்களை ஆன்லைனில் தேடுவது (GitHub timeout தவிர்க்க)
MAX_ONLINE_LOOKUPS = 60

TRACKING_PARAMS = {"origin", "ref", "utm_source", "utm_medium"}

# ---------------------------------------------------------
# 1. மொழி -> இயல்புநிலை மாநிலம் (Default State)
# ---------------------------------------------------------
LANG_DEFAULT_STATE = {
    "Tamil": "Tamil Nadu",
    "Malayalam": "Kerala",
    "Kannada": "Karnataka",
    "Telugu": "Andhra Pradesh",
    "Hindi": "India",
    "English": "International",
}

STATE_DEFAULT_LANG = {
    "tamil nadu": ("Tamil Nadu", "Tamil"),
    "puducherry": ("Puducherry", "Tamil"),
    "pondicherry": ("Puducherry", "Tamil"),
    "kerala": ("Kerala", "Malayalam"),
    "karnataka": ("Karnataka", "Kannada"),
    "andhra pradesh": ("Andhra Pradesh", "Telugu"),
    "telangana": ("Telangana", "Telugu"),
    "delhi": ("India", "Hindi"),
    "uttar pradesh": ("India", "Hindi"),
    "madhya pradesh": ("India", "Hindi"),
    "rajasthan": ("India", "Hindi"),
    "bihar": ("India", "Hindi"),
    "haryana": ("India", "Hindi"),
    "maharashtra": ("India", "Hindi"),
}

# ---------------------------------------------------------
# 2. மாவட்டம் -> (மாநிலம், மொழி)
# ---------------------------------------------------------
DISTRICT_INFO = {
    # Tamil Nadu (38 Districts + Puducherry)
    "Chennai": ("Tamil Nadu", "Tamil"), "Chengalpattu": ("Tamil Nadu", "Tamil"),
    "Kanchipuram": ("Tamil Nadu", "Tamil"), "Tiruvallur": ("Tamil Nadu", "Tamil"),
    "Vellore": ("Tamil Nadu", "Tamil"), "Ranipet": ("Tamil Nadu", "Tamil"),
    "Tirupathur": ("Tamil Nadu", "Tamil"), "Tiruvannamalai": ("Tamil Nadu", "Tamil"),
    "Villupuram": ("Tamil Nadu", "Tamil"), "Kallakurichi": ("Tamil Nadu", "Tamil"),
    "Cuddalore": ("Tamil Nadu", "Tamil"), "Dharmapuri": ("Tamil Nadu", "Tamil"),
    "Krishnagiri": ("Tamil Nadu", "Tamil"), "Salem": ("Tamil Nadu", "Tamil"),
    "Namakkal": ("Tamil Nadu", "Tamil"), "Erode": ("Tamil Nadu", "Tamil"),
    "Tiruppur": ("Tamil Nadu", "Tamil"), "Coimbatore": ("Tamil Nadu", "Tamil"),
    "Nilgiris": ("Tamil Nadu", "Tamil"), "Dindigul": ("Tamil Nadu", "Tamil"),
    "Karur": ("Tamil Nadu", "Tamil"), "Trichy": ("Tamil Nadu", "Tamil"),
    "Perambalur": ("Tamil Nadu", "Tamil"), "Ariyalur": ("Tamil Nadu", "Tamil"),
    "Thanjavur": ("Tamil Nadu", "Tamil"), "Tiruvarur": ("Tamil Nadu", "Tamil"),
    "Nagapattinam": ("Tamil Nadu", "Tamil"), "Mayiladuthurai": ("Tamil Nadu", "Tamil"),
    "Pudukkottai": ("Tamil Nadu", "Tamil"), "Sivagangai": ("Tamil Nadu", "Tamil"),
    "Madurai": ("Tamil Nadu", "Tamil"), "Theni": ("Tamil Nadu", "Tamil"),
    "Virudhunagar": ("Tamil Nadu", "Tamil"), "Ramanathapuram": ("Tamil Nadu", "Tamil"),
    "Thoothukudi": ("Tamil Nadu", "Tamil"), "Tirunelveli": ("Tamil Nadu", "Tamil"),
    "Tenkasi": ("Tamil Nadu", "Tamil"), "Kanyakumari": ("Tamil Nadu", "Tamil"),
    "Puducherry": ("Puducherry", "Tamil"), "Karaikal": ("Puducherry", "Tamil"),

    # Kerala (14 Districts)
    "Thiruvananthapuram": ("Kerala", "Malayalam"), "Kollam": ("Kerala", "Malayalam"),
    "Pathanamthitta": ("Kerala", "Malayalam"), "Alappuzha": ("Kerala", "Malayalam"),
    "Kottayam": ("Kerala", "Malayalam"), "Idukki": ("Kerala", "Malayalam"),
    "Ernakulam": ("Kerala", "Malayalam"), "Thrissur": ("Kerala", "Malayalam"),
    "Palakkad": ("Kerala", "Malayalam"), "Malappuram": ("Kerala", "Malayalam"),
    "Kozhikode": ("Kerala", "Malayalam"), "Wayanad": ("Kerala", "Malayalam"),
    "Kannur": ("Kerala", "Malayalam"), "Kasaragod": ("Kerala", "Malayalam"),

    # Karnataka
    "Bengaluru": ("Karnataka", "Kannada"), "Mysuru": ("Karnataka", "Kannada"),
    "Dakshina Kannada": ("Karnataka", "Kannada"), "Udupi": ("Karnataka", "Kannada"),
    "Dharwad": ("Karnataka", "Kannada"), "Belagavi": ("Karnataka", "Kannada"),
    "Kalaburagi": ("Karnataka", "Kannada"), "Shivamogga": ("Karnataka", "Kannada"),
    "Tumakuru": ("Karnataka", "Kannada"), "Davanagere": ("Karnataka", "Kannada"),
    "Ballari": ("Karnataka", "Kannada"), "Mandya": ("Karnataka", "Kannada"),
    "Hassan": ("Karnataka", "Kannada"), "Kodagu": ("Karnataka", "Kannada"),
    "Chikkamagaluru": ("Karnataka", "Kannada"), "Kolar": ("Karnataka", "Kannada"),
    "Vijayapura": ("Karnataka", "Kannada"), "Raichur": ("Karnataka", "Kannada"),
    "Bidar": ("Karnataka", "Kannada"), "Bagalkote": ("Karnataka", "Kannada"),
    "Chitradurga": ("Karnataka", "Kannada"), "Gadag": ("Karnataka", "Kannada"),
    "Haveri": ("Karnataka", "Kannada"), "Koppal": ("Karnataka", "Kannada"),
    "Uttara Kannada": ("Karnataka", "Kannada"), "Yadgir": ("Karnataka", "Kannada"),

    # Andhra Pradesh & Telangana
    "Hyderabad": ("Telangana", "Telugu"), "Warangal": ("Telangana", "Telugu"),
    "Karimnagar": ("Telangana", "Telugu"), "Nizamabad": ("Telangana", "Telugu"),
    "Khammam": ("Telangana", "Telugu"), "Nalgonda": ("Telangana", "Telugu"),
    "Visakhapatnam": ("Andhra Pradesh", "Telugu"), "NTR": ("Andhra Pradesh", "Telugu"),
    "Guntur": ("Andhra Pradesh", "Telugu"), "Tirupati": ("Andhra Pradesh", "Telugu"),
    "Nellore": ("Andhra Pradesh", "Telugu"), "Kurnool": ("Andhra Pradesh", "Telugu"),
    "Kakinada": ("Andhra Pradesh", "Telugu"), "East Godavari": ("Andhra Pradesh", "Telugu"),
    "West Godavari": ("Andhra Pradesh", "Telugu"), "Anantapur": ("Andhra Pradesh", "Telugu"),
    "Kadapa": ("Andhra Pradesh", "Telugu"), "Chittoor": ("Andhra Pradesh", "Telugu"),
    "Prakasam": ("Andhra Pradesh", "Telugu"), "Eluru": ("Andhra Pradesh", "Telugu"),
    "Srikakulam": ("Andhra Pradesh", "Telugu"), "Vizianagaram": ("Andhra Pradesh", "Telugu"),
    "Krishna": ("Andhra Pradesh", "Telugu"), "Palnadu": ("Andhra Pradesh", "Telugu"),
}

# ---------------------------------------------------------
# 3. மாவட்ட மாற்றுப் பெயர்கள் (ஆங்கிலம் + தமிழ்)
# ---------------------------------------------------------
DISTRICT_ALIASES = {
    "chennai": "Chennai", "சென்னை": "Chennai", "madras": "Chennai",
    "chengalpattu": "Chengalpattu", "செங்கல்பட்டு": "Chengalpattu",
    "kanchipuram": "Kanchipuram", "kancheepuram": "Kanchipuram", "காஞ்சிபுரம்": "Kanchipuram",
    "tiruvallur": "Tiruvallur", "thiruvallur": "Tiruvallur", "திருவள்ளூர்": "Tiruvallur",
    "vellore": "Vellore", "வேலூர்": "Vellore",
    "ranipet": "Ranipet", "ராணிப்பேட்டை": "Ranipet",
    "tirupathur": "Tirupathur", "tirupattur": "Tirupathur", "திருப்பத்தூர்": "Tirupathur",
    "tiruvannamalai": "Tiruvannamalai", "thiruvannamalai": "Tiruvannamalai", "திருவண்ணாமலை": "Tiruvannamalai",
    "villupuram": "Villupuram", "viluppuram": "Villupuram", "விழுப்புரம்": "Villupuram",
    "kallakurichi": "Kallakurichi", "கள்ளக்குறிச்சி": "Kallakurichi",
    "cuddalore": "Cuddalore", "கடலூர்": "Cuddalore",
    "dharmapuri": "Dharmapuri", "தர்மபுரி": "Dharmapuri", "தருமபுரி": "Dharmapuri",
    "krishnagiri": "Krishnagiri", "கிருஷ்ணகிரி": "Krishnagiri",
    "salem": "Salem", "சேலம்": "Salem",
    "namakkal": "Namakkal", "நாமக்கல்": "Namakkal",
    "erode": "Erode", "ஈரோடு": "Erode",
    "tiruppur": "Tiruppur", "tirupur": "Tiruppur", "திருப்பூர்": "Tiruppur",
    "coimbatore": "Coimbatore", "kovai": "Coimbatore", "கோவை": "Coimbatore", "கோயம்புத்தூர்": "Coimbatore",
    "nilgiris": "Nilgiris", "the nilgiris": "Nilgiris", "நீலகிரி": "Nilgiris",
    "dindigul": "Dindigul", "திண்டுக்கல்": "Dindigul",
    "karur": "Karur", "கரூர்": "Karur",
    "trichy": "Trichy", "tiruchirappalli": "Trichy", "tiruchirapalli": "Trichy", "திருச்சி": "Trichy",
    "perambalur": "Perambalur", "பெரம்பலூர்": "Perambalur",
    "ariyalur": "Ariyalur", "அரியலூர்": "Ariyalur",
    "thanjavur": "Thanjavur", "tanjore": "Thanjavur", "தஞ்சாவூர்": "Thanjavur", "தஞ்சை": "Thanjavur",
    "tiruvarur": "Tiruvarur", "thiruvarur": "Tiruvarur", "திருவாரூர்": "Tiruvarur",
    "nagapattinam": "Nagapattinam", "nagai": "Nagapattinam", "நாகப்பட்டினம்": "Nagapattinam", "நாகை": "Nagapattinam",
    "mayiladuthurai": "Mayiladuthurai", "மயிலாடுதுறை": "Mayiladuthurai",
    "pudukkottai": "Pudukkottai", "pudukottai": "Pudukkottai", "புதுக்கோட்டை": "Pudukkottai",
    "sivagangai": "Sivagangai", "sivaganga": "Sivagangai", "சிவகங்கை": "Sivagangai",
    "madurai": "Madurai", "மதுரை": "Madurai",
    "theni": "Theni", "தேனி": "Theni",
    "virudhunagar": "Virudhunagar", "விருதுநகர்": "Virudhunagar",
    "ramanathapuram": "Ramanathapuram", "ramnad": "Ramanathapuram", "ராமநாதபுரம்": "Ramanathapuram", "இராமநாதபுரம்": "Ramanathapuram",
    "thoothukudi": "Thoothukudi", "tuticorin": "Thoothukudi", "தூத்துக்குடி": "Thoothukudi",
    "tirunelveli": "Tirunelveli", "nellai": "Tirunelveli", "திருநெல்வேலி": "Tirunelveli", "நெல்லை": "Tirunelveli",
    "tenkasi": "Tenkasi", "தென்காசி": "Tenkasi",
    "kanyakumari": "Kanyakumari", "kanniyakumari": "Kanyakumari", "kumari": "Kanyakumari", "கன்னியாகுமரி": "Kanyakumari", "குமரி": "Kanyakumari",
    "puducherry": "Puducherry", "pondicherry": "Puducherry", "புதுச்சேரி": "Puducherry", "பாண்டிச்சேரி": "Puducherry",
    "karaikal": "Karaikal", "காரைக்கால்": "Karaikal",

    # Kerala
    "thiruvananthapuram": "Thiruvananthapuram", "trivandrum": "Thiruvananthapuram",
    "kollam": "Kollam", "pathanamthitta": "Pathanamthitta",
    "alappuzha": "Alappuzha", "alleppey": "Alappuzha",
    "kottayam": "Kottayam", "idukki": "Idukki",
    "ernakulam": "Ernakulam", "thrissur": "Thrissur", "trichur": "Thrissur",
    "palakkad": "Palakkad", "malappuram": "Malappuram",
    "kozhikode": "Kozhikode", "calicut": "Kozhikode",
    "wayanad": "Wayanad", "kannur": "Kannur", "kasaragod": "Kasaragod",

    # Karnataka
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "bengaluru urban": "Bengaluru", "bengaluru rural": "Bengaluru",
    "mysuru": "Mysuru", "mysore": "Mysuru",
    "dakshina kannada": "Dakshina Kannada", "udupi": "Udupi",
    "dharwad": "Dharwad", "belagavi": "Belagavi", "belgaum": "Belagavi",
    "kalaburagi": "Kalaburagi", "gulbarga": "Kalaburagi",
    "shivamogga": "Shivamogga", "shimoga": "Shivamogga",
    "tumakuru": "Tumakuru", "tumkur": "Tumakuru",
    "davanagere": "Davanagere", "ballari": "Ballari", "bellary": "Ballari",
    "mandya": "Mandya", "hassan": "Hassan", "kodagu": "Kodagu", "coorg": "Kodagu",
    "chikkamagaluru": "Chikkamagaluru", "kolar": "Kolar",
    "vijayapura": "Vijayapura", "bijapur": "Vijayapura", "raichur": "Raichur",

    # Andhra & Telangana
    "hyderabad": "Hyderabad", "warangal": "Warangal", "karimnagar": "Karimnagar",
    "nizamabad": "Nizamabad", "khammam": "Khammam", "nalgonda": "Nalgonda",
    "visakhapatnam": "Visakhapatnam", "vizag": "Visakhapatnam",
    "guntur": "Guntur", "tirupati": "Tirupati", "nellore": "Nellore", "sri potti sriramulu nellore": "Nellore",
    "kurnool": "Kurnool", "kakinada": "Kakinada", "anantapur": "Anantapur",
    "kadapa": "Kadapa", "ysr": "Kadapa", "chittoor": "Chittoor", "eluru": "Eluru",
    "srikakulam": "Srikakulam", "vizianagaram": "Vizianagaram", "krishna": "Krishna",
}

# ---------------------------------------------------------
# 4. முக்கிய ஊர் / தாலுகா -> (ஊர், மாவட்டம்)
# ---------------------------------------------------------
TOWN_TO_DISTRICT = {
    "tambaram": ("Tambaram", "Chengalpattu"), "mahabalipuram": ("Mahabalipuram", "Chengalpattu"),
    "sriperumbudur": ("Sriperumbudur", "Kanchipuram"),
    "avadi": ("Avadi", "Tiruvallur"), "ponneri": ("Ponneri", "Tiruvallur"), "tiruttani": ("Tiruttani", "Tiruvallur"),
    "gudiyatham": ("Gudiyatham", "Vellore"), "குடியாத்தம்": ("Gudiyatham", "Vellore"), "katpadi": ("Katpadi", "Vellore"),
    "arakkonam": ("Arakkonam", "Ranipet"), "arcot": ("Arcot", "Ranipet"), "walajah": ("Walajah", "Ranipet"),
    "ambur": ("Ambur", "Tirupathur"), "vaniyambadi": ("Vaniyambadi", "Tirupathur"), "jolarpet": ("Jolarpet", "Tirupathur"),
    "arni": ("Arni", "Tiruvannamalai"), "polur": ("Polur", "Tiruvannamalai"), "vandavasi": ("Vandavasi", "Tiruvannamalai"), "chengam": ("Chengam", "Tiruvannamalai"),
    "tindivanam": ("Tindivanam", "Villupuram"), "gingee": ("Gingee", "Villupuram"),
    "ulundurpet": ("Ulundurpet", "Kallakurichi"), "sankarapuram": ("Sankarapuram", "Kallakurichi"), "chinnasalem": ("Chinnasalem", "Kallakurichi"),
    "panruti": ("Panruti", "Cuddalore"), "பண்ருட்டி": ("Panruti", "Cuddalore"), "chidambaram": ("Chidambaram", "Cuddalore"), "neyveli": ("Neyveli", "Cuddalore"), "vriddhachalam": ("Vriddhachalam", "Cuddalore"), "virudhachalam": ("Vriddhachalam", "Cuddalore"),
    "harur": ("Harur", "Dharmapuri"), "palacode": ("Palacode", "Dharmapuri"), "pennagaram": ("Pennagaram", "Dharmapuri"),
    "hosur": ("Hosur", "Krishnagiri"), "ஓசூர்": ("Hosur", "Krishnagiri"), "denkanikottai": ("Denkanikottai", "Krishnagiri"),
    "attur": ("Attur", "Salem"), "mettur": ("Mettur", "Salem"), "sankari": ("Sankari", "Salem"), "omalur": ("Omalur", "Salem"), "edappadi": ("Edappadi", "Salem"), "yercaud": ("Yercaud", "Salem"),
    "tiruchengode": ("Tiruchengode", "Namakkal"), "திருச்செங்கோடு": ("Tiruchengode", "Namakkal"), "rasipuram": ("Rasipuram", "Namakkal"), "paramathi velur": ("Paramathi Velur", "Namakkal"), "kumarapalayam": ("Kumarapalayam", "Namakkal"), "komarapalayam": ("Kumarapalayam", "Namakkal"),
    "gobichettipalayam": ("Gobichettipalayam", "Erode"), "gobi": ("Gobichettipalayam", "Erode"), "bhavani": ("Bhavani", "Erode"), "sathyamangalam": ("Sathyamangalam", "Erode"), "perundurai": ("Perundurai", "Erode"), "anthiyur": ("Anthiyur", "Erode"),
    "avinashi": ("Avinashi", "Tiruppur"), "palladam": ("Palladam", "Tiruppur"), "udumalpet": ("Udumalpet", "Tiruppur"), "dharapuram": ("Dharapuram", "Tiruppur"), "kangeyam": ("Kangeyam", "Tiruppur"), "kangayam": ("Kangeyam", "Tiruppur"),
    "pollachi": ("Pollachi", "Coimbatore"), "பொள்ளாச்சி": ("Pollachi", "Coimbatore"), "mettupalayam": ("Mettupalayam", "Coimbatore"), "sulur": ("Sulur", "Coimbatore"), "valparai": ("Valparai", "Coimbatore"),
    "ooty": ("Ooty", "Nilgiris"), "udhagamandalam": ("Ooty", "Nilgiris"), "ஊட்டி": ("Ooty", "Nilgiris"), "coonoor": ("Coonoor", "Nilgiris"), "gudalur": ("Gudalur", "Nilgiris"), "kotagiri": ("Kotagiri", "Nilgiris"),
    "palani": ("Palani", "Dindigul"), "பழனி": ("Palani", "Dindigul"), "oddanchatram": ("Oddanchatram", "Dindigul"), "kodaikanal": ("Kodaikanal", "Dindigul"), "batlagundu": ("Batlagundu", "Dindigul"), "natham": ("Natham", "Dindigul"),
    "kulithalai": ("Kulithalai", "Karur"), "aravakurichi": ("Aravakurichi", "Karur"),
    "srirangam": ("Srirangam", "Trichy"), "lalgudi": ("Lalgudi", "Trichy"), "manapparai": ("Manapparai", "Trichy"), "musiri": ("Musiri", "Trichy"), "thuraiyur": ("Thuraiyur", "Trichy"),
    "jayankondam": ("Jayankondam", "Ariyalur"),
    "kumbakonam": ("Kumbakonam", "Thanjavur"), "கும்பகோணம்": ("Kumbakonam", "Thanjavur"), "pattukkottai": ("Pattukkottai", "Thanjavur"), "பட்டுக்கோட்டை": ("Pattukkottai", "Thanjavur"), "orathanadu": ("Orathanadu", "Thanjavur"), "papanasam": ("Papanasam", "Thanjavur"),
    "mannargudi": ("Mannargudi", "Tiruvarur"), "thiruthuraipoondi": ("Thiruthuraipoondi", "Tiruvarur"), "nannilam": ("Nannilam", "Tiruvarur"),
    "vedaranyam": ("Vedaranyam", "Nagapattinam"), "velankanni": ("Velankanni", "Nagapattinam"),
    "sirkazhi": ("Sirkazhi", "Mayiladuthurai"), "sirkali": ("Sirkazhi", "Mayiladuthurai"),
    "aranthangi": ("Aranthangi", "Pudukkottai"), "alangudi": ("Alangudi", "Pudukkottai"), "viralimalai": ("Viralimalai", "Pudukkottai"),
    "karaikudi": ("Karaikudi", "Sivagangai"), "காரைக்குடி": ("Karaikudi", "Sivagangai"), "devakottai": ("Devakottai", "Sivagangai"), "manamadurai": ("Manamadurai", "Sivagangai"),
    "melur": ("Melur", "Madurai"), "usilampatti": ("Usilampatti", "Madurai"), "thirumangalam": ("Thirumangalam", "Madurai"), "vadipatti": ("Vadipatti", "Madurai"),
    "periyakulam": ("Periyakulam", "Theni"), "bodinayakanur": ("Bodinayakanur", "Theni"), "cumbum": ("Cumbum", "Theni"), "uthamapalayam": ("Uthamapalayam", "Theni"), "andipatti": ("Andipatti", "Theni"),
    "sivakasi": ("Sivakasi", "Virudhunagar"), "சிவகாசி": ("Sivakasi", "Virudhunagar"), "rajapalayam": ("Rajapalayam", "Virudhunagar"), "srivilliputhur": ("Srivilliputhur", "Virudhunagar"), "aruppukkottai": ("Aruppukkottai", "Virudhunagar"), "sattur": ("Sattur", "Virudhunagar"),
    "paramakudi": ("Paramakudi", "Ramanathapuram"), "rameswaram": ("Rameswaram", "Ramanathapuram"), "kamuthi": ("Kamuthi", "Ramanathapuram"),
    "kovilpatti": ("Kovilpatti", "Thoothukudi"), "கோவில்பட்டி": ("Kovilpatti", "Thoothukudi"), "tiruchendur": ("Tiruchendur", "Thoothukudi"), "kayalpattinam": ("Kayalpattinam", "Thoothukudi"), "sathankulam": ("Sathankulam", "Thoothukudi"),
    "ambasamudram": ("Ambasamudram", "Tirunelveli"), "valliyur": ("Valliyur", "Tirunelveli"), "வள்ளியூர்": ("Valliyur", "Tirunelveli"), "nanguneri": ("Nanguneri", "Tirunelveli"), "tisaiyanvilai": ("Tisaiyanvilai", "Tirunelveli"), "kalakad": ("Kalakad", "Tirunelveli"),
    "sankarankovil": ("Sankarankovil", "Tenkasi"), "kadayanallur": ("Kadayanallur", "Tenkasi"), "shenkottai": ("Shenkottai", "Tenkasi"), "sengottai": ("Sengottai", "Tenkasi"), "alangulam": ("Alangulam", "Tenkasi"), "ஆலங்குளம்": ("Alangulam", "Tenkasi"), "surandai": ("Surandai", "Tenkasi"), "சுரண்டை": ("Surandai", "Tenkasi"), "pavoorchatram": ("Pavoorchatram", "Tenkasi"), "puliyangudi": ("Puliyangudi", "Tenkasi"), "courtallam": ("Courtallam", "Tenkasi"),
    "nagercoil": ("Nagercoil", "Kanyakumari"), "நாகர்கோவில்": ("Nagercoil", "Kanyakumari"), "marthandam": ("Marthandam", "Kanyakumari"), "kuzhithurai": ("Kuzhithurai", "Kanyakumari"), "thuckalay": ("Thuckalay", "Kanyakumari"), "colachel": ("Colachel", "Kanyakumari"), "karungal": ("Karungal", "Kanyakumari"),

    # Kerala Towns
    "kochi": ("Kochi", "Ernakulam"), "cochin": ("Kochi", "Ernakulam"), "aluva": ("Aluva", "Ernakulam"), "muvattupuzha": ("Muvattupuzha", "Ernakulam"),
    "guruvayur": ("Guruvayur", "Thrissur"), "chalakudy": ("Chalakudy", "Thrissur"),
    "munnar": ("Munnar", "Idukki"), "thodupuzha": ("Thodupuzha", "Idukki"),
    "tirur": ("Tirur", "Malappuram"), "manjeri": ("Manjeri", "Malappuram"), "perinthalmanna": ("Perinthalmanna", "Malappuram"),
    "thalassery": ("Thalassery", "Kannur"), "payyanur": ("Payyanur", "Kannur"), "pattambi": ("Pattambi", "Palakkad"),

    # Karnataka Towns
    "mangaluru": ("Mangaluru", "Dakshina Kannada"), "mangalore": ("Mangaluru", "Dakshina Kannada"),
    "hubballi": ("Hubballi", "Dharwad"), "hubli": ("Hubballi", "Dharwad"),
    "hospet": ("Hospet", "Ballari"), "manipal": ("Manipal", "Udupi"), "bhatkal": ("Bhatkal", "Uttara Kannada"),

    # Andhra & Telangana Towns
    "vijayawada": ("Vijayawada", "NTR"), "rajahmundry": ("Rajahmundry", "East Godavari"),
    "ongole": ("Ongole", "Prakasam"), "secunderabad": ("Secunderabad", "Hyderabad"), "bhimavaram": ("Bhimavaram", "West Godavari"),
}

# ---------------------------------------------------------
# 5. மொழி கண்டறியும் பிரபல சேனல் & கீவேர்ட் பட்டியல்
# ---------------------------------------------------------
LANGUAGE_KEYWORDS = {
    "Tamil": [
        "tamil", "tamizh", "kollywood", "sun tv", "sun music", "sun news", "sun life", "ktv", "adithya",
        "vijay tv", "star vijay", "zee tamil", "kalaignar", "isaiaruvi", "murasu", "sirippoli", "seithigal",
        "polimer", "puthiya thalaimurai", "thanthi", "news7 tamil", "news18 tamil", "jaya tv", "jaya plus",
        "jaya max", "raj tv", "raj musix", "raj digital", "makkal tv", "vasanth tv", "vendhar", "captain",
        "sathiyam", "malaimurasu", "velicham", "win tv", "imayam", "madhimugam", "peppertv", "mk tv",
        "moon tv", "anandham", "sana tv", "sakthi tv", "roja tv", "bhagyam", "nijam tv", "thamil",
    ],
    "Malayalam": [
        "malayalam", "kerala", "mollywood", "asianet", "mazhavil", "manorama", "flowers tv", "surya tv",
        "surya movies", "surya music", "surya comedy", "kairali", "amrita tv", "jeevan tv", "kaumudy",
        "mathrubhumi", "mediaone", "twentyfour", "24 news", "reporter tv", "janam tv", "jaihind",
        "safari tv", "we tv", "kappa tv", "goodness tv", "shalom tv", "harvest tv", "news18 kerala",
        "zee keralam", "dd malayalam", "acv", "kerala vision",
    ],
    "Kannada": [
        "kannada", "karnataka", "sandalwood", "udaya", "colors kannada", "zee kannada", "star suvarna",
        "suvarna news", "tv9 kannada", "public tv", "public music", "public movies", "digvijaya",
        "kasturi", "news18 kannada", "power tv", "btv", "raj news kannada", "sri sankara", "dd chandana",
        "ayush tv", "chintu tv", "namma tv",
    ],
    "Telugu": [
        "telugu", "andhra", "telangana", "tollywood", "etv telugu", "etv plus", "etv cinema", "etv abhiruchi",
        "etv andhra", "etv telangana", "gemini tv", "gemini movies", "gemini music", "gemini comedy",
        "star maa", "maa movies", "maa music", "maa gold", "zee telugu", "zee cinemalu", "tv9 telugu",
        "ntv telugu", "tv5 news", "abn andhra", "sakshi tv", "v6 news", "t news", "10tv", "hmtv",
        "mahaa news", "99tv", "svbc", "bhakti tv", "vanitha tv", "dd saptagiri", "dd yadagiri",
    ],
    "Hindi": [
        "hindi", "bollywood", "aaj tak", "abp news", "zee news", "zee tv", "zee cinema", "star plus",
        "star gold", "sony sab", "sony max", "sony tv", "colors tv", "ndtv india", "india tv",
        "republic bharat", "news18 india", "dd national", "dd bharati", "dd news", "dangal",
        "b4u", "9xm", "mastiii", "sanskar", "aastha", "bhojpuri", "marathi", "gujarati", "punjabi",
    ],
    "English": [
        "english", "bbc", "cnn", "al jazeera", "wion", "cnbc", "bloomberg", "fox news", "sky news",
        "france 24", "dw news", "euronews", "hbo", "movies now", "mnx", "romedy now", "star movies",
        "sony pix", "discovery", "nat geo", "national geographic", "animal planet", "history tv",
        "tlc", "cartoon network", "pogo", "nickelodeon", "disney", "espn", "star sports", "sony ten",
    ],
}

CHANNEL_SUFFIXES = r"(?:tv|hd|news|live|plus|media|vision|music|movies|cable|digital|network|channel|24|365|tamil|malayalam|kannada|telugu)?"


# ---------------------------------------------------------
# 6. Geo Cache & ஆன்லைன் ஆட்டோ தேடல் (OSM + India Post)
# ---------------------------------------------------------
class OnlineGeoResolver:
    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        self.cache: dict[str, dict] = {}
        self.lookups_done = 0
        self.dirty = False
        if cache_path.exists():
            try:
                self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}

    def save(self):
        if self.dirty:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps(self.cache, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )

    def clean_district_name(self, raw: str) -> str:
        cleaned = re.sub(r"\b(district|taluk|sub-district|tehsil|city)\b", "", raw or "", flags=re.IGNORECASE).strip()
        low = cleaned.lower()
        if low in DISTRICT_ALIASES:
            return DISTRICT_ALIASES[low]
        for k, v in DISTRICT_ALIASES.items():
            if k == low or (len(k) >= 4 and k in low):
                return v
        return cleaned.title() if cleaned else ""

    def lookup(self, place: str) -> tuple[str, str, str]:
        """ஊர் பெயரை ஆன்லைனில் தேடி (district, state, language) தரும்."""
        key = re.sub(r"\s+", " ", (place or "").strip()).lower()
        if not key or len(key) < 3 or key in {"unknown", "none", "null", "general", "india", "tamil", "plc", "local"}:
            return ("", "", "")

        if key in self.cache:
            entry = self.cache[key]
            return (entry.get("district", ""), entry.get("state", ""), entry.get("language", ""))

        if self.lookups_done >= MAX_ONLINE_LOOKUPS:
            return ("", "", "")

        self.lookups_done += 1
        district, state, language = self._query_nominatim(place)
        if not district:
            district, state, language = self._query_indiapost(place)

        self.cache[key] = {"district": district, "state": state, "language": language}
        self.dirty = True
        return (district, state, language)

    def _query_nominatim(self, place: str) -> tuple[str, str, str]:
        try:
            q = urllib.parse.quote(f"{place}, India")
            url = f"https://nominatim.openstreetmap.org/search?q={q}&format=json&addressdetails=1&limit=1"
            req = urllib.request.Request(url, headers={"User-Agent": "OorLiveChannelClassifier/1.0 (github.com/gokul-vk)"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            time.sleep(1.05)  # OSM rate-limit மரியாதை
            if not data:
                return ("", "", "")
            addr = data[0].get("address", {})
            raw_dist = addr.get("state_district") or addr.get("county") or addr.get("city") or ""
            raw_state = (addr.get("state") or "").strip()
            district = self.clean_district_name(raw_dist)
            if district in DISTRICT_INFO:
                st, lg = DISTRICT_INFO[district]
                return (district, st, lg)
            if raw_state.lower() in STATE_DEFAULT_LANG:
                st, lg = STATE_DEFAULT_LANG[raw_state.lower()]
                return (district, st, lg)
        except Exception:
            pass
        return ("", "", "")

    def _query_indiapost(self, place: str) -> tuple[str, str, str]:
        try:
            q = urllib.parse.quote(place.strip())
            url = f"https://api.postalpincode.in/postoffice/{q}"
            req = urllib.request.Request(url, headers={"User-Agent": "OorLiveChannelClassifier/1.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data and isinstance(data, list) and data[0].get("Status") == "Success":
                po = data[0]["PostOffice"][0]
                district = self.clean_district_name(po.get("District", ""))
                raw_state = (po.get("State") or "").strip()
                if district in DISTRICT_INFO:
                    st, lg = DISTRICT_INFO[district]
                    return (district, st, lg)
                if raw_state.lower() in STATE_DEFAULT_LANG:
                    st, lg = STATE_DEFAULT_LANG[raw_state.lower()]
                    return (district, st, lg)
        except Exception:
            pass
        return ("", "", "")


# ---------------------------------------------------------
# 7. Deep Scanning Helpers
# ---------------------------------------------------------
def keyword_match(text: str, kw: str, allow_compound: bool = True) -> bool:
    if any(ord(c) > 127 for c in kw):  # Tamil / Unicode
        return kw in text
    if re.search(rf"\b{re.escape(kw)}\b", text, flags=re.IGNORECASE):
        return True
    if allow_compound and len(kw) >= 4:
        # MaduraiTV, KovaiPlus, SalemNews போன்ற இணைந்த பெயர்களைப் பிடிக்கும்
        if re.search(rf"(?<![a-z]){re.escape(kw)}{CHANNEL_SUFFIXES}(?![a-z])", text, flags=re.IGNORECASE):
            return True
    return False


def detect_language_deep(
    text_pool: str,
    attrs: dict,
    existing_lang: str = "",
    existing_state: str = "",
) -> tuple[str, str]:
    """எந்தச் சேனலும் மொழி தெரியாமல் போகாதவாறு ஆழமாக மொழியைக் கண்டறியும்."""
    # 1. ஏற்கனவே தெளிவான மொழி இருந்தால்
    if existing_lang and existing_lang.strip().lower() not in {"", "unknown", "none", "other"}:
        lang = existing_lang.strip().title()
        state = existing_state or LANG_DEFAULT_STATE.get(lang, "India")
        return (state, lang)

    # 2. M3U Attributes (tvg-name-ta, tvg-language போன்றவை)
    tvg_lang = (attrs.get("tvg-language") or "").strip().lower()
    for lang_name in ("Tamil", "Malayalam", "Kannada", "Telugu", "Hindi", "English"):
        if lang_name.lower() in tvg_lang:
            return (LANG_DEFAULT_STATE[lang_name], lang_name)

    if attrs.get("tvg-name-ta"):
        return ("Tamil Nadu", "Tamil")
    if attrs.get("tvg-name-ml"):
        return ("Kerala", "Malayalam")
    if attrs.get("tvg-name-kn"):
        return ("Karnataka", "Kannada")
    if attrs.get("tvg-name-te"):
        return ("Andhra Pradesh", "Telugu")
    if attrs.get("tvg-name-hi"):
        return ("India", "Hindi")

    # 3. Unicode எழுத்து வடிவம் (100% துல்லியம்)
    if re.search(r"[\u0B80-\u0BFF]", text_pool):
        return ("Tamil Nadu", "Tamil")
    if re.search(r"[\u0D00-\u0D7F]", text_pool):
        return ("Kerala", "Malayalam")
    if re.search(r"[\u0C80-\u0CFF]", text_pool):
        return ("Karnataka", "Kannada")
    if re.search(r"[\u0C00-\u0C7F]", text_pool):
        return ("Andhra Pradesh", "Telugu")
    if re.search(r"[\u0900-\u097F]", text_pool):
        return ("India", "Hindi")

    # 4. பிரபல சேனல் பெயர்கள் & மொழி கீவேர்டுகள் (URL + Logo + Name + Group)
    lower_pool = text_pool.lower()
    for lang_name, keywords in LANGUAGE_KEYWORDS.items():
        for kw in keywords:
            if keyword_match(lower_pool, kw, allow_compound=True):
                return (LANG_DEFAULT_STATE[lang_name], lang_name)

    # 5. மாநிலம் மட்டும் தெரிந்திருந்தால்
    if existing_state and existing_state.strip().lower() in STATE_DEFAULT_LANG:
        return STATE_DEFAULT_LANG[existing_state.strip().lower()]

    # 6. ஆங்கில எழுத்துக்களில் மட்டும் இருந்தால் English எனப் பிரிக்கும்
    if re.search(r"[A-Za-z]", text_pool):
        return (LANG_DEFAULT_STATE["English"], "English")

    return ("India", "English")


def extract_place_candidates(region_raw: str, name_eng: str, name_ta: str) -> list[str]:
    """ஆன்லைன் தேடலுக்காக tvg-region மற்றும் (ஊர் பெயர்) பகுதியை மட்டும் பிரித்தெடுக்கும்."""
    candidates = []
    if region_raw and region_raw.strip().lower() not in {"unknown", "none", "null", "general", "பொது"}:
        for part in re.split(r"[;,/|]+", region_raw):
            p = part.strip()
            if p and len(p) >= 3:
                candidates.append(p)
    # பெயருக்குள் அடைப்புக்குறியில் உள்ள ஊர்: எ.கா "Surya TV (Polur)" அல்லது "ஆனந்தம் (தென்காசி)"
    for text in (name_eng, name_ta):
        for m in re.findall(r"\(([^()]{3,35})\)", text or ""):
            val = m.strip()
            if val.lower() not in {"hd", "sd", "live", "tamil", "tata play", "cloud7", "phoenix", "backup"}:
                candidates.append(val)
    return candidates


def detect_location_and_language(
    geo: OnlineGeoResolver,
    region_raw: str,
    name_eng: str,
    name_ta: str,
    group_title: str,
    url: str,
    logo: str,
    attrs: dict,
    existing_state: str = "",
    existing_lang: str = "",
) -> tuple[str, str, str]:
    clean_region = "" if (region_raw or "").strip().lower() in {"", "unknown", "none", "null"} else region_raw.strip()
    tvg_id = attrs.get("tvg-id", "")

    # URL & Logo-ல் உள்ள வார்த்தைகளையும் சேர்த்து ஆழமாக ஸ்கேன் செய்யும்
    url_tokens = re.sub(r"[^a-zA-Z0-9]+", " ", f"{tvg_id} {url} {logo}")
    primary_pool = f"{clean_region} | {name_eng} | {name_ta} | {group_title}"
    full_pool = f"{primary_pool} | {url_tokens}"

    town = ""
    district = ""
    state = ""
    language = ""

    # அடுக்கு 1: உள்ளூர் ஊர் (Town) பட்டியல்
    for kw in sorted(TOWN_TO_DISTRICT.keys(), key=len, reverse=True):
        if keyword_match(full_pool, kw, allow_compound=True):
            town, district = TOWN_TO_DISTRICT[kw]
            break

    # அடுக்கு 2: உள்ளூர் மாவட்டம் (District) பட்டியல்
    if not district:
        for kw in sorted(DISTRICT_ALIASES.keys(), key=len, reverse=True):
            if keyword_match(full_pool, kw, allow_compound=True):
                district = DISTRICT_ALIASES[kw]
                break

    # அடுக்கு 3: ஆன்லைன் ஆட்டோ தேடல் (OSM + India Post) - தெரியாத ஊர்/கிராமம் இருந்தால்
    if not district:
        for candidate in extract_place_candidates(clean_region, name_eng, name_ta):
            d, st, lg = geo.lookup(candidate)
            if d:
                district = d
                if candidate.lower() != d.lower() and not any(ord(c) > 127 for c in candidate):
                    town = candidate.title()
                state, language = st, lg
                break

    # மாநிலம் & மொழி உறுதிப்படுத்தல்
    if district and district in DISTRICT_INFO:
        state, language = DISTRICT_INFO[district]
    elif not language:
        state, language = detect_language_deep(full_pool, attrs, existing_lang, existing_state)

    # Region வடிவமைப்பு: மாவட்டம் கிடைத்தால் "Town;District" / "District", இல்லையென்றால் "General" (பொது)
    if town and district and town.lower() != district.lower():
        final_region = f"{town};{district}"
    elif district:
        final_region = district
    else:
        final_region = GENERAL_REGION_LABEL

    return final_region, state, language


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path.rstrip("/"),
        parsed.params,
        urlencode(query_pairs),
        ""
    ))


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9\u0B80-\u0BFF\u0D00-\u0D7F\u0C80-\u0CFF\u0C00-\u0C7F]+", "", (name or "").lower()).strip()


def extract_m3u_entries(content: str, geo: OnlineGeoResolver) -> list[dict]:
    channels = []
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXTINF"):
            stream_url = ""
            j = i + 1
            while j < len(lines):
                if not lines[j].startswith("#") and lines[j].startswith(("http://", "https://", "rtmp://", "rtsp://")):
                    stream_url = lines[j].strip()
                    break
                if lines[j].startswith("#EXTINF"):
                    break
                j += 1

            if stream_url:
                attrs = dict(re.findall(r'([a-zA-Z0-9_-]+)="([^"]*)"', line))
                stripped = re.sub(r'[a-zA-Z0-9_-]+="[^"]*"', "", line)
                name_eng = stripped.split(",", 1)[1].strip() if "," in stripped else ""
                tvg_name_ta = (
                    attrs.get("tvg-name-ta")
                    or attrs.get("tvg-name-ml")
                    or attrs.get("tvg-name-kn")
                    or attrs.get("tvg-name-te")
                    or name_eng
                ).strip()
                group_title = attrs.get("group-title", "").strip() or "PLC"
                region_raw = attrs.get("tvg-region", "").strip()
                logo = attrs.get("tvg-logo", "").strip()

                region, state, language = detect_location_and_language(
                    geo, region_raw, name_eng, tvg_name_ta, group_title, stream_url, logo, attrs
                )

                channels.append({
                    "state": state,
                    "language": language,
                    "tvg_name_ta": tvg_name_ta,
                    "name_eng": name_eng or tvg_name_ta,
                    "group_title": group_title,
                    "region": region,
                    "logo": logo,
                    "url": stream_url,
                    "status": "active",
                    "active": True,
                })
            i = j + 1
        else:
            i += 1
    return channels


def extract_json_entries(content: str, geo: OnlineGeoResolver) -> list[dict]:
    channels = []
    decoder = json.JSONDecoder()
    idx = 0
    n = len(content)
    while idx < n:
        if content[idx] in "[{":
            try:
                obj, end = decoder.raw_decode(content, idx)
                items = obj if isinstance(obj, list) else (obj.get("channels", [obj]) if isinstance(obj, dict) else [])
                for item in items:
                    if not isinstance(item, dict) or not item.get("url"):
                        continue
                    name_eng = (item.get("name_eng") or item.get("name") or "").strip()
                    tvg_name_ta = (item.get("tvg_name_ta") or name_eng).strip()
                    group_title = (item.get("group_title") or "PLC").strip()
                    region_raw = (item.get("region") or "").strip()
                    logo = (item.get("logo") or "").strip()
                    stream_url = item["url"].strip()

                    region, state, language = detect_location_and_language(
                        geo, region_raw, name_eng, tvg_name_ta, group_title, stream_url, logo, {},
                        item.get("state", ""), item.get("language", "")
                    )
                    channels.append({
                        "state": state,
                        "language": language,
                        "tvg_name_ta": tvg_name_ta,
                        "name_eng": name_eng or tvg_name_ta,
                        "group_title": group_title,
                        "region": region,
                        "logo": logo,
                        "url": stream_url,
                        "status": item.get("status", "active"),
                        "active": item.get("active", True),
                    })
                idx = end
                continue
            except json.JSONDecodeError:
                pass
        idx += 1
    return channels


def merge_missing_fields(primary: dict, dup: dict) -> None:
    for field in ("tvg_name_ta", "name_eng", "logo", "group_title"):
        if not primary.get(field) and dup.get(field):
            primary[field] = dup[field]
    # முதலில் General என இருந்து, டூப்ளிகேட்டில் சரியான மாவட்டம் இருந்தால் அதை எடுத்துக்கொள்ளும்
    if primary.get("region") == GENERAL_REGION_LABEL and dup.get("region") != GENERAL_REGION_LABEL:
        primary["region"] = dup["region"]
        primary["state"] = dup["state"]
        primary["language"] = dup["language"]


def main():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(f"Paste file not found: {INPUT_FILE}")

    geo = OnlineGeoResolver(GEO_CACHE_FILE)
    raw_text = INPUT_FILE.read_text(encoding="utf-8", errors="replace")

    all_raw = extract_m3u_entries(raw_text, geo) + extract_json_entries(raw_text, geo)
    geo.save()

    if not all_raw:
        raise RuntimeError("No M3U or JSON channels detected in sources/all_paste.txt")

    seen_by_url: dict[str, dict] = {}
    seen_by_name_lang: dict[tuple[str, str], dict] = {}
    unique_channels: list[dict] = []
    duplicates: list[dict] = []

    for ch in all_raw:
        norm_url = normalize_url(ch["url"])
        norm_name = normalize_name(ch["name_eng"] or ch["tvg_name_ta"])
        lang_key = (ch["language"].lower(), norm_name)

        if not norm_url:
            continue

        if norm_url in seen_by_url:
            primary = seen_by_url[norm_url]
            merge_missing_fields(primary, ch)
            dup = dict(ch)
            dup["duplicate_reason"] = "same_url"
            dup["kept_name"] = primary["name_eng"]
            dup["kept_url"] = primary["url"]
            duplicates.append(dup)
            continue

        if MERGE_SAME_NAME_DIFFERENT_URL and norm_name and lang_key in seen_by_name_lang:
            primary = seen_by_name_lang[lang_key]
            merge_missing_fields(primary, ch)
            dup = dict(ch)
            dup["duplicate_reason"] = "same_name"
            dup["kept_name"] = primary["name_eng"]
            dup["kept_url"] = primary["url"]
            duplicates.append(dup)
            continue

        seen_by_url[norm_url] = ch
        if norm_name:
            seen_by_name_lang[lang_key] = ch
        unique_channels.append(ch)

    final_channels = []
    by_language: dict[str, list[dict]] = {}

    for idx, ch in enumerate(unique_channels, start=1):
        entry = {"id": str(idx), **ch}
        final_channels.append(entry)
        lang_slug = re.sub(r"[^a-z0-9]+", "_", ch["language"].lower()).strip("_") or "english"
        by_language.setdefault(lang_slug, []).append(entry)

    OUTPUT_MERGED.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_MERGED.write_text(json.dumps(final_channels, ensure_ascii=False, indent=2), encoding="utf-8")
    OUTPUT_DUPLICATES.write_text(json.dumps(duplicates, ensure_ascii=False, indent=2), encoding="utf-8")

    OUTPUT_BY_LANG_DIR.mkdir(parents=True, exist_ok=True)
    for lang_slug, items in sorted(by_language.items()):
        (OUTPUT_BY_LANG_DIR / f"{lang_slug}.json").write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

    print(
        f"Done! Total Raw: {len(all_raw)} | Unique: {len(final_channels)} | "
        f"Duplicates: {len(duplicates)} | Online Geo Lookups: {geo.lookups_done}"
    )
    for lang_slug, items in sorted(by_language.items()):
        general_count = sum(1 for x in items if x["region"] == GENERAL_REGION_LABEL)
        district_count = len(items) - general_count
        print(f"  - {lang_slug}.json: {len(items)} total ({district_count} with district, {general_count} {GENERAL_REGION_LABEL})")


if __name__ == "__main__":
    main()
