import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

INPUT_FILE = Path("sources/all_paste.txt")
GEO_CACHE_FILE = Path("geo_cache.json")
OUTPUT_MERGED = Path("channels_raw.json")
OUTPUT_DUPLICATES = Path("duplicates.json")
OUTPUT_BY_LANG_DIR = Path("by_language")

GENERAL_REGION_LABEL = "General"
MERGE_SAME_NAME_DIFFERENT_URL = False
MAX_ONLINE_LOOKUPS = 60
TRACKING_PARAMS = {"origin", "ref", "utm_source", "utm_medium"}

# ---------------------------------------------------------
# 1. வெளிநாடுகள் (International Tab-க்காக முதலில் சோதிக்கப்படும்)
# ---------------------------------------------------------
INTERNATIONAL_KEYWORDS = {
    "Sri Lanka": [
        "sri lanka", "srilanka", "lanka", "eelam", "jaffna", "colombo", "trincomalee", "batticaloa",
        "kandy", "vavuniya", "mannar", "kilinochchi", "யாழ்ப்பாணம்", "கொழும்பு", "இலங்கை", "ஈழம்",
        "shakthi tv", "dan tv", "ibc tamil", "vasantham tv", "capital tv", "nethra tv", "sooriyan",
        "rupavahini", "sirasa", "derana", "hiru tv", "swarnavahini", "itn sri lanka", "tbc london",
        "varnam tv", "yarl", "lankasri",
    ],
    "Malaysia": [
        "malaysia", "kuala lumpur", "penang", "johor", "selangor", "மலேசியா",
        "astro vaanavil", "astro vinmeen", "astro vellithirai", "astro ulagam", "rtm tv2", "bernama",
    ],
    "Singapore": [
        "singapore", "சிங்கப்பூர்", "mediacorp", "vasantham sg", "channel newsasia", "cna",
    ],
    "UK": [
        "united kingdom", "london", "british", "லண்டன்", "bbc news", "bbc world", "sky news",
        "itv", "deepam tv", "athavan tv", "ttn", "ibc uk", "uk tamil", "britain",
    ],
    "USA": [
        "united states", "usa", "america", "new york", "california", "cnn", "fox news",
        "nbc news", "abc news", "cbs news", "bloomberg", "cnbc", "espn", "hbo", "nasa tv",
    ],
    "Canada": [
        "canada", "toronto", "montreal", "கனடா", "tamil vision", "tvi", "atn", "ctv news",
    ],
    "Europe": [
        "europe", "france", "paris", "germany", "berlin", "switzerland", "swiss", "italy", "spain",
        "france 24", "dw news", "euronews", "euro tamil", "gtv", "rtn",
    ],
    "Middle East": [
        "uae", "dubai", "abu dhabi", "qatar", "saudi", "oman", "kuwait", "bahrain", "middle east",
        "arabic", "al jazeera", "mbc", "dubai tv", "துபாய்",
    ],
    "Australia": [
        "australia", "sydney", "melbourne", "ஆஸ்திரேலியா", "abc australia", "sbs",
    ],
}

# ---------------------------------------------------------
# 2. மொழி -> இயல்புநிலை மாநிலம் & மாநிலம் -> மொழி
# ---------------------------------------------------------
LANG_DEFAULT_STATE = {
    "Tamil": "Tamil Nadu",
    "Telugu": "Andhra Pradesh",
    "Malayalam": "Kerala",
    "Kannada": "Karnataka",
    "Hindi": "India",
    "Marathi": "Maharashtra",
    "Bengali": "West Bengal",
    "Gujarati": "Gujarat",
    "Punjabi": "Punjab",
    "English": "International",
    "International": "International",
}

STATE_DEFAULT_LANG = {
    "tamil nadu": ("Tamil Nadu", "Tamil"),
    "puducherry": ("Puducherry", "Tamil"),
    "pondicherry": ("Puducherry", "Tamil"),
    "kerala": ("Kerala", "Malayalam"),
    "karnataka": ("Karnataka", "Kannada"),
    "andhra pradesh": ("Andhra Pradesh", "Telugu"),
    "telangana": ("Telangana", "Telugu"),
    "maharashtra": ("Maharashtra", "Hindi"),
    "delhi": ("Delhi", "Hindi"),
    "uttar pradesh": ("Uttar Pradesh", "Hindi"),
    "madhya pradesh": ("Madhya Pradesh", "Hindi"),
    "rajasthan": ("Rajasthan", "Hindi"),
    "bihar": ("Bihar", "Hindi"),
    "haryana": ("Haryana", "Hindi"),
    "gujarat": ("Gujarat", "Hindi"),
    "punjab": ("Punjab", "Hindi"),
    "west bengal": ("West Bengal", "Hindi"),
    "odisha": ("Odisha", "Hindi"),
    "assam": ("Assam", "Hindi"),
    "jharkhand": ("Jharkhand", "Hindi"),
    "chhattisgarh": ("Chhattisgarh", "Hindi"),
    "goa": ("Goa", "Hindi"),
}

# ---------------------------------------------------------
# 3. மாவட்டம் -> (மாநிலம், மொழி)
# ---------------------------------------------------------
DISTRICT_INFO = {
    # Tamil Nadu & Puducherry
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

    # Karnataka (All 31 Districts)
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
    "Chamarajanagar": ("Karnataka", "Kannada"), "Chikkaballapur": ("Karnataka", "Kannada"),
    "Ramanagara": ("Karnataka", "Kannada"), "Vijayanagara": ("Karnataka", "Kannada"),

    # Andhra Pradesh & Telangana
    "Hyderabad": ("Telangana", "Telugu"), "Warangal": ("Telangana", "Telugu"),
    "Karimnagar": ("Telangana", "Telugu"), "Nizamabad": ("Telangana", "Telugu"),
    "Khammam": ("Telangana", "Telugu"), "Nalgonda": ("Telangana", "Telugu"),
    "Adilabad": ("Telangana", "Telugu"), "Mahabubnagar": ("Telangana", "Telugu"),
    "Medak": ("Telangana", "Telugu"), "Rangareddy": ("Telangana", "Telugu"),
    "Sangareddy": ("Telangana", "Telugu"), "Siddipet": ("Telangana", "Telugu"),
    "Suryapet": ("Telangana", "Telugu"), "Hanamkonda": ("Telangana", "Telugu"),
    "Visakhapatnam": ("Andhra Pradesh", "Telugu"), "NTR": ("Andhra Pradesh", "Telugu"),
    "Guntur": ("Andhra Pradesh", "Telugu"), "Tirupati": ("Andhra Pradesh", "Telugu"),
    "Nellore": ("Andhra Pradesh", "Telugu"), "Kurnool": ("Andhra Pradesh", "Telugu"),
    "Kakinada": ("Andhra Pradesh", "Telugu"), "East Godavari": ("Andhra Pradesh", "Telugu"),
    "West Godavari": ("Andhra Pradesh", "Telugu"), "Anantapur": ("Andhra Pradesh", "Telugu"),
    "Kadapa": ("Andhra Pradesh", "Telugu"), "Chittoor": ("Andhra Pradesh", "Telugu"),
    "Prakasam": ("Andhra Pradesh", "Telugu"), "Eluru": ("Andhra Pradesh", "Telugu"),
    "Srikakulam": ("Andhra Pradesh", "Telugu"), "Vizianagaram": ("Andhra Pradesh", "Telugu"),
    "Krishna": ("Andhra Pradesh", "Telugu"), "Palnadu": ("Andhra Pradesh", "Telugu"),
    "Bapatla": ("Andhra Pradesh", "Telugu"), "Nandyal": ("Andhra Pradesh", "Telugu"),
    "Annamayya": ("Andhra Pradesh", "Telugu"), "Konaseema": ("Andhra Pradesh", "Telugu"),

    # Other Major Indian Cities/Districts
    "Mumbai": ("Maharashtra", "Hindi"), "Thane": ("Maharashtra", "Hindi"),
    "Pune": ("Maharashtra", "Hindi"), "Nagpur": ("Maharashtra", "Hindi"),
    "Nashik": ("Maharashtra", "Hindi"), "New Delhi": ("Delhi", "Hindi"),
    "Noida": ("Uttar Pradesh", "Hindi"), "Lucknow": ("Uttar Pradesh", "Hindi"),
    "Varanasi": ("Uttar Pradesh", "Hindi"), "Jaipur": ("Rajasthan", "Hindi"),
    "Ahmedabad": ("Gujarat", "Hindi"), "Surat": ("Gujarat", "Hindi"),
    "Kolkata": ("West Bengal", "Hindi"), "Patna": ("Bihar", "Hindi"),
    "Bhopal": ("Madhya Pradesh", "Hindi"), "Indore": ("Madhya Pradesh", "Hindi"),
    "Chandigarh": ("Punjab", "Hindi"), "Amritsar": ("Punjab", "Hindi"),
}

DISTRICT_ALIASES = {
    # Tamil Nadu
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
    "thiruvananthapuram": "Thiruvananthapuram", "trivandrum": "Thiruvananthapuram", "திருவனந்தபுரம்": "Thiruvananthapuram",
    "kollam": "Kollam", "கொல்லம்": "Kollam", "pathanamthitta": "Pathanamthitta",
    "alappuzha": "Alappuzha", "alleppey": "Alappuzha",
    "kottayam": "Kottayam", "கோட்டயம்": "Kottayam", "idukki": "Idukki", "இடுக்கி": "Idukki",
    "ernakulam": "Ernakulam", "எர்ணாகுளம்": "Ernakulam",
    "thrissur": "Thrissur", "trichur": "Thrissur", "திருச்சூர்": "Thrissur",
    "palakkad": "Palakkad", "பாலக்காடு": "Palakkad", "malappuram": "Malappuram", "மலப்புரம்": "Malappuram",
    "kozhikode": "Kozhikode", "calicut": "Kozhikode", "கோழிக்கோடு": "Kozhikode",
    "wayanad": "Wayanad", "வயநாடு": "Wayanad", "kannur": "Kannur", "கண்ணூர்": "Kannur", "kasaragod": "Kasaragod",

    # Karnataka
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "பெங்களூரு": "Bengaluru", "பெங்களூர்": "Bengaluru",
    "mysuru": "Mysuru", "mysore": "Mysuru", "மைசூர்": "Mysuru",
    "dakshina kannada": "Dakshina Kannada", "udupi": "Udupi", "உடுப்பி": "Udupi",
    "dharwad": "Dharwad", "belagavi": "Belagavi", "belgaum": "Belagavi",
    "kalaburagi": "Kalaburagi", "gulbarga": "Kalaburagi",
    "shivamogga": "Shivamogga", "shimoga": "Shivamogga",
    "tumakuru": "Tumakuru", "tumkur": "Tumakuru",
    "davanagere": "Davanagere", "ballari": "Ballari", "bellary": "Ballari",
    "mandya": "Mandya", "hassan": "Hassan", "kodagu": "Kodagu", "coorg": "Kodagu",
    "chikkamagaluru": "Chikkamagaluru", "kolar": "Kolar", "கோலார்": "Kolar",
    "vijayapura": "Vijayapura", "bijapur": "Vijayapura", "raichur": "Raichur",
    "koppal": "Koppal", "bidar": "Bidar", "bagalkote": "Bagalkote", "bagalkot": "Bagalkote",
    "chitradurga": "Chitradurga", "gadag": "Gadag", "haveri": "Haveri",
    "uttara kannada": "Uttara Kannada", "yadgir": "Yadgir", "chamarajanagar": "Chamarajanagar",
    "chikkaballapur": "Chikkaballapur", "ramanagara": "Ramanagara",

    # Andhra & Telangana
    "hyderabad": "Hyderabad", "ஹைதராபாத்": "Hyderabad",
    "warangal": "Warangal", "karimnagar": "Karimnagar", "nizamabad": "Nizamabad",
    "khammam": "Khammam", "nalgonda": "Nalgonda", "adilabad": "Adilabad",
    "visakhapatnam": "Visakhapatnam", "vizag": "Visakhapatnam", "விசாகப்பட்டினம்": "Visakhapatnam",
    "guntur": "Guntur", "குண்டூர்": "Guntur", "tirupati": "Tirupati", "திருப்பதி": "Tirupati",
    "nellore": "Nellore", "நெல்லூர்": "Nellore", "kurnool": "Kurnool",
    "kakinada": "Kakinada", "anantapur": "Anantapur", "kadapa": "Kadapa",
    "chittoor": "Chittoor", "சித்தூர்": "Chittoor", "eluru": "Eluru",
    "srikakulam": "Srikakulam", "vizianagaram": "Vizianagaram", "krishna": "Krishna",
    "east godavari": "East Godavari", "west godavari": "West Godavari", "prakasam": "Prakasam",
    "palnadu": "Palnadu", "nandyal": "Nandyal",

    # Other Indian Cities
    "mumbai": "Mumbai", "மும்பை": "Mumbai", "thane": "Thane", "pune": "Pune",
    "nagpur": "Nagpur", "nashik": "Nashik", "new delhi": "New Delhi", "delhi": "New Delhi",
    "noida": "Noida", "lucknow": "Lucknow", "jaipur": "Jaipur", "ahmedabad": "Ahmedabad",
    "surat": "Surat", "kolkata": "Kolkata", "patna": "Patna", "bhopal": "Bhopal",
    "indore": "Indore", "chandigarh": "Chandigarh", "amritsar": "Amritsar",
}

TOWN_TO_DISTRICT = {
    # Tamil Nadu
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
    "kochi": ("Kochi", "Ernakulam"), "cochin": ("Kochi", "Ernakulam"), "கொச்சி": ("Kochi", "Ernakulam"),
    "aluva": ("Aluva", "Ernakulam"), "muvattupuzha": ("Muvattupuzha", "Ernakulam"), "angamaly": ("Angamaly", "Ernakulam"),
    "guruvayur": ("Guruvayur", "Thrissur"), "chalakudy": ("Chalakudy", "Thrissur"), "kunnamkulam": ("Kunnamkulam", "Thrissur"),
    "munnar": ("Munnar", "Idukki"), "thodupuzha": ("Thodupuzha", "Idukki"), "kattappana": ("Kattappana", "Idukki"),
    "tirur": ("Tirur", "Malappuram"), "manjeri": ("Manjeri", "Malappuram"), "perinthalmanna": ("Perinthalmanna", "Malappuram"),
    "thalassery": ("Thalassery", "Kannur"), "payyanur": ("Payyanur", "Kannur"), "pattambi": ("Pattambi", "Palakkad"),
    "ottapalam": ("Ottapalam", "Palakkad"), "pala": ("Pala", "Kottayam"), "changanassery": ("Changanassery", "Kottayam"),

    # Karnataka Towns
    "mangaluru": ("Mangaluru", "Dakshina Kannada"), "mangalore": ("Mangaluru", "Dakshina Kannada"),
    "hubballi": ("Hubballi", "Dharwad"), "hubli": ("Hubballi", "Dharwad"),
    "hospet": ("Hospet", "Ballari"), "manipal": ("Manipal", "Udupi"), "bhatkal": ("Bhatkal", "Uttara Kannada"),
    "puttur": ("Puttur", "Dakshina Kannada"), "kundapura": ("Kundapura", "Udupi"),

    # Andhra & Telangana Towns
    "vijayawada": ("Vijayawada", "NTR"), "விஜயவாடா": ("Vijayawada", "NTR"),
    "rajahmundry": ("Rajahmundry", "East Godavari"), "ongole": ("Ongole", "Prakasam"),
    "secunderabad": ("Secunderabad", "Hyderabad"), "bhimavaram": ("Bhimavaram", "West Godavari"),
    "machilipatnam": ("Machilipatnam", "Krishna"), "tenali": ("Tenali", "Guntur"), "proddatur": ("Proddatur", "Kadapa"),
}

LANGUAGE_KEYWORDS = {
    "Malayalam": [
        "malayalam", "kerala", "mollywood", "asianet", "mazhavil", "manorama", "flowers tv", "surya tv",
        "surya movies", "surya music", "surya comedy", "kairali", "amrita tv", "jeevan tv", "kaumudy",
        "mathrubhumi", "mediaone", "twentyfour", "24 news", "reporter tv", "janam tv", "jaihind",
        "safari tv", "kappa tv", "goodness tv", "shalom tv", "harvest tv", "news18 kerala",
        "zee keralam", "dd malayalam", "acv", "kerala vision", "malayali", "malabar", "travancore",
    ],
    "Kannada": [
        "kannada", "karnataka", "sandalwood", "udaya", "colors kannada", "zee kannada", "star suvarna",
        "suvarna news", "tv9 kannada", "public tv", "public music", "public movies", "digvijaya",
        "kasturi", "news18 kannada", "power tv", "btv", "raj news kannada", "sri sankara", "dd chandana",
        "ayush tv", "chintu tv", "namma tv", "tulunadu", "daijiworld", "v4 stream", "spandana",
    ],
    "Telugu": [
        "telugu", "andhra", "telangana", "tollywood", "etv telugu", "etv plus", "etv cinema", "etv abhiruchi",
        "etv andhra", "etv telangana", "gemini tv", "gemini movies", "gemini music", "gemini comedy",
        "star maa", "maa movies", "maa music", "maa gold", "zee telugu", "zee cinemalu", "tv9 telugu",
        "ntv telugu", "tv5 news", "abn andhra", "sakshi tv", "v6 news", "t news", "10tv", "hmtv",
        "mahaa news", "99tv", "svbc", "bhakti tv", "vanitha tv", "dd saptagiri", "dd yadagiri",
        "tollywood tv", "cvr news", "prime9", "bharat today", "big tv telugu",
    ],
    "Hindi": [
        "hindi", "bollywood", "aaj tak", "abp news", "zee news", "zee tv", "zee cinema", "star plus",
        "star gold", "sony sab", "sony max", "sony tv", "colors tv", "ndtv india", "india tv",
        "republic bharat", "news18 india", "dd national", "dd bharati", "dd news", "dangal",
        "b4u", "9xm", "mastiii", "sanskar", "aastha", "bhojpuri", "marathi", "gujarati", "punjabi",
        "zing", "zoom tv", "shemaroo", "goldmines",
    ],
    "Tamil": [
        "tamil", "tamizh", "kollywood", "sun tv", "sun music", "sun news", "sun life", "ktv", "adithya",
        "vijay tv", "star vijay", "zee tamil", "kalaignar", "isaiaruvi", "murasu", "sirippoli", "seithigal",
        "polimer", "puthiya thalaimurai", "thanthi", "news7 tamil", "news18 tamil", "jaya tv", "jaya plus",
        "jaya max", "raj tv", "raj musix", "raj digital", "makkal tv", "vasanth tv", "vendhar", "captain",
        "sathiyam", "malaimurasu", "velicham", "win tv", "imayam", "madhimugam", "peppertv", "mk tv",
        "moon tv", "anandham", "sana tv", "sakthi tv", "roja tv", "bhagyam", "nijam tv", "thamil",
    ],
    "English": [
        "english", "bbc", "cnn", "al jazeera", "wion", "cnbc", "bloomberg", "fox news", "sky news",
        "france 24", "dw news", "euronews", "hbo", "movies now", "mnx", "romedy now", "star movies",
        "sony pix", "discovery", "nat geo", "national geographic", "animal planet", "history tv",
        "tlc", "cartoon network", "pogo", "nickelodeon", "disney", "espn", "star sports", "sony ten",
    ],
}

CHANNEL_SUFFIXES = r"(?:tv|hd|news|live|plus|media|vision|music|movies|cable|digital|network|channel|24|365)?"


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
            self.cache_path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8")

    def clean_district_name(self, raw: str) -> str:
        cleaned = re.sub(r"\b(district|taluk|sub-district|tehsil|city)\b", "", raw or "", flags=re.IGNORECASE).strip()
        low = cleaned.lower()
        if low in DISTRICT_ALIASES:
            return DISTRICT_ALIASES[low]
        for k, v in DISTRICT_ALIASES.items():
            if k == low or (len(k) >= 4 and k in low):
                return v
        return cleaned.title() if cleaned else ""

    def lookup(self, place: str) -> tuple[str, str, str, str]:
        """(district, state, language, country) தரும் — இந்தியா & வெளிநாடு இரண்டிலும் தேடும்."""
        key = re.sub(r"\s+", " ", (place or "").strip()).lower()
        if not key or len(key) < 3 or key in {"unknown", "none", "null", "general", "plc", "local", "india"}:
            return ("", "", "", "")

        if key in self.cache:
            e = self.cache[key]
            return (e.get("district", ""), e.get("state", ""), e.get("language", ""), e.get("country", ""))

        if self.lookups_done >= MAX_ONLINE_LOOKUPS:
            return ("", "", "", "")

        self.lookups_done += 1
        district, state, language, country = self._query_nominatim(place)
        if not district and not country:
            district, state, language, country = self._query_indiapost(place)

        self.cache[key] = {"district": district, "state": state, "language": language, "country": country}
        self.dirty = True
        return (district, state, language, country)

    def _query_nominatim(self, place: str) -> tuple[str, str, str, str]:
        try:
            q = urllib.parse.quote(place.strip())
            url = f"https://nominatim.openstreetmap.org/search?q={q}&format=json&addressdetails=1&limit=1"
            req = urllib.request.Request(url, headers={"User-Agent": "OorLiveChannelClassifier/2.0 (github.com/gokul-vk)"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            time.sleep(1.05)
            if not data:
                return ("", "", "", "")
            addr = data[0].get("address", {})
            country = (addr.get("country") or "").strip()
            country_code = (addr.get("country_code") or "").lower()

            # வெளிநாட்டு ஊர் என்றால் நேரடியாக அந்த நாட்டைத் திருப்பி அனுப்பும்
            if country_code and country_code != "in":
                country_label = "UK" if country_code == "gb" else ("USA" if country_code == "us" else country)
                return ("", country_label, "", country_label)

            raw_dist = addr.get("state_district") or addr.get("county") or addr.get("city") or ""
            raw_state = (addr.get("state") or "").strip()
            district = self.clean_district_name(raw_dist)
            if district in DISTRICT_INFO:
                st, lg = DISTRICT_INFO[district]
                return (district, st, lg, "India")
            if raw_state.lower() in STATE_DEFAULT_LANG:
                st, lg = STATE_DEFAULT_LANG[raw_state.lower()]
                return (district, st, lg, "India")
        except Exception:
            pass
        return ("", "", "", "")

    def _query_indiapost(self, place: str) -> tuple[str, str, str, str]:
        try:
            q = urllib.parse.quote(place.strip())
            url = f"https://api.postalpincode.in/postoffice/{q}"
            req = urllib.request.Request(url, headers={"User-Agent": "OorLiveChannelClassifier/2.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data and isinstance(data, list) and data[0].get("Status") == "Success":
                po = data[0]["PostOffice"][0]
                district = self.clean_district_name(po.get("District", ""))
                raw_state = (po.get("State") or "").strip()
                if district in DISTRICT_INFO:
                    st, lg = DISTRICT_INFO[district]
                    return (district, st, lg, "India")
                if raw_state.lower() in STATE_DEFAULT_LANG:
                    st, lg = STATE_DEFAULT_LANG[raw_state.lower()]
                    return (district, st, lg, "India")
        except Exception:
            pass
        return ("", "", "", "")


def keyword_match(text: str, kw: str, allow_compound: bool = True) -> bool:
    if any(ord(c) > 127 for c in kw):
        return kw in text
    if re.search(rf"\b{re.escape(kw)}\b", text, flags=re.IGNORECASE):
        return True
    if allow_compound and len(kw) >= 4:
        if re.search(rf"(?<![a-z]){re.escape(kw)}{CHANNEL_SUFFIXES}(?![a-z])", text, flags=re.IGNORECASE):
            return True
    return False


def detect_international(text_pool: str) -> str:
    for country, kws in INTERNATIONAL_KEYWORDS.items():
        for kw in kws:
            if keyword_match(text_pool, kw, allow_compound=False):
                return country
    return ""


def detect_language_deep(text_pool: str, attrs: dict, existing_lang: str = "", existing_state: str = "") -> tuple[str, str]:
    # 1. Unicode எழுத்து வடிவம் (மிகத் துல்லியமானது)
    if re.search(r"[\u0D00-\u0D7F]", text_pool):
        return ("Kerala", "Malayalam")
    if re.search(r"[\u0C80-\u0CFF]", text_pool):
        return ("Karnataka", "Kannada")
    if re.search(r"[\u0C00-\u0C7F]", text_pool):
        return ("Andhra Pradesh", "Telugu")
    if re.search(r"[\u0900-\u097F]", text_pool):
        return ("India", "Hindi")

    # 2. M3U explicit tvg-language
    tvg_lang = (attrs.get("tvg-language") or "").strip().lower()
    for lang_name in ("Malayalam", "Kannada", "Telugu", "Hindi", "Tamil", "English"):
        if lang_name.lower() in tvg_lang:
            return (LANG_DEFAULT_STATE[lang_name], lang_name)

    # 3. பிரபல சேனல் பெயர் & மொழி கீவேர்டுகள் (தமிழ் அல்லாத மொழிகளை முதலில் சரிபார்க்கும்)
    lower_pool = text_pool.lower()
    for lang_name in ("Malayalam", "Kannada", "Telugu", "Hindi", "Tamil", "English"):
        for kw in LANGUAGE_KEYWORDS[lang_name]:
            if keyword_match(lower_pool, kw, allow_compound=True):
                return (LANG_DEFAULT_STATE[lang_name], lang_name)

    # 4. தமிழ் எழுத்து வடிவம்
    if re.search(r"[\u0B80-\u0BFF]", text_pool):
        return ("Tamil Nadu", "Tamil")

    # 5. பழைய JSON-ல் ஏற்கனவே தெளிவான மொழி இருந்தால்
    if existing_lang and existing_lang.strip().lower() not in {"", "unknown", "none", "other"}:
        lang = existing_lang.strip().title()
        state = existing_state or LANG_DEFAULT_STATE.get(lang, "India")
        return (state, lang)

    # 6. மாநிலம் மட்டும் தெரிந்திருந்தால்
    if existing_state and existing_state.strip().lower() in STATE_DEFAULT_LANG:
        return STATE_DEFAULT_LANG[existing_state.strip().lower()]

    return ("International", "English")


def extract_place_candidates(region_raw: str, name_eng: str, name_ta: str) -> list[str]:
    candidates = []
    if region_raw and region_raw.strip().lower() not in {"unknown", "none", "null", "general", "பொது"}:
        for part in re.split(r"[;,/|]+", region_raw):
            p = part.strip()
            if p and len(p) >= 3:
                candidates.append(p)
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
    url_tokens = re.sub(r"[^a-zA-Z0-9]+", " ", f"{tvg_id} {url} {logo}")
    primary_pool = f"{clean_region} | {name_eng} | {name_ta} | {group_title}"
    full_pool = f"{primary_pool} | {url_tokens}"

    # அடுக்கு 0: வெளிநாட்டு சேனலா என முதலில் சோதிக்கும் (International டேப்)
    foreign_country = detect_international(primary_pool)
    if not foreign_country and existing_state in INTERNATIONAL_KEYWORDS:
        foreign_country = existing_state
    if foreign_country:
        _, detected_lang = detect_language_deep(primary_pool, attrs, existing_lang, "")
        # வெளிநாட்டுத் தமிழ் சேனலுக்கு Tamil, மற்றவற்றிற்கு English/International
        final_lang = "Tamil" if detected_lang == "Tamil" else (detected_lang if detected_lang in ("Malayalam", "Telugu", "Kannada", "Hindi") else "International")
        return (foreign_country, foreign_country, final_lang)

    town = ""
    district = ""
    state = ""
    language = ""

    # அடுக்கு 1: உள்ளூர் ஊர் பட்டியல்
    for kw in sorted(TOWN_TO_DISTRICT.keys(), key=len, reverse=True):
        if keyword_match(full_pool, kw, allow_compound=True):
            town, district = TOWN_TO_DISTRICT[kw]
            break

    # அடுக்கு 2: மாவட்டப் பட்டியல்
    if not district:
        for kw in sorted(DISTRICT_ALIASES.keys(), key=len, reverse=True):
            if keyword_match(full_pool, kw, allow_compound=True):
                district = DISTRICT_ALIASES[kw]
                break

    # அடுக்கு 3: மாநிலப் பெயர் நேரடியாக இருந்தால் (எ.கா: Kerala, Karnataka, Andhra Pradesh)
    if not district:
        for st_kw, (st_name, st_lang) in STATE_DEFAULT_LANG.items():
            if keyword_match(primary_pool, st_kw, allow_compound=False):
                state, language = st_name, st_lang
                break

    # அடுக்கு 4: ஆன்லைன் ஆட்டோ தேடல் (இந்தியா + வெளிநாடு)
    if not district and not state:
        for candidate in extract_place_candidates(clean_region, name_eng, name_ta):
            d, st, lg, country = geo.lookup(candidate)
            if country and country != "India":
                _, detected_lang = detect_language_deep(primary_pool, attrs, existing_lang, "")
                final_lang = "Tamil" if detected_lang == "Tamil" else "International"
                return (country, country, final_lang)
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

    # ---------------------------------------------------------
    # OorLive ஆப் கார்டுகளுக்கான துல்லியமான region வடிவமைப்பு:
    # 1. Tamil Nadu / Puducherry -> "Town;District" | "District" | "General"
    # 2. Other Indian States -> "District;State" | "State" (General-ல் மறையாமல் இருக்க!)
    # 3. Foreign / International -> "International"
    # ---------------------------------------------------------
    if state in ("Tamil Nadu", "Puducherry"):
        if town and district and town.lower() != district.lower():
            final_region = f"{town};{district}"
        elif district:
            final_region = district
        else:
            final_region = GENERAL_REGION_LABEL
    elif state == "International":
        final_region = "International"
    else:
        # வெளிமாநிலம்: எப்போதும் மாநிலப் பெயர் கடைசியில் வரும் (எ.கா: Koppal;Karnataka அல்லது Karnataka)
        if district and district.lower() != state.lower():
            final_region = f"{district};{state}"
        else:
            final_region = state

    return final_region, state, language


def split_pipe_url(raw_url: str, vlc_headers: dict) -> tuple[str, dict]:
    """URL-ல் ஒட்டியிருக்கும் |Referer=...&User-Agent=... பகுதியைப் பிரித்து URL-ஐச் சுத்தப்படுத்தும்."""
    headers = dict(vlc_headers)
    url = (raw_url or "").strip()
    if "|" in url:
        base, pipe_part = url.split("|", 1)
        url = base.strip()
        for pair in pipe_part.split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                k_low = k.strip().lower()
                v_clean = urllib.parse.unquote(v.strip())
                if k_low in ("user-agent", "useragent", "ua"):
                    headers["User-Agent"] = v_clean
                elif k_low in ("referer", "referrer"):
                    headers["Referer"] = v_clean
                elif k_low == "origin":
                    headers["Origin"] = v_clean
    # URL-ல் இடைவெளி (Space) இருந்தால் %20 ஆக மாற்றும் (http_400 தவிர்க்க)
    url = url.replace(" ", "%20")
    return url, headers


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
            vlc_headers = {}
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if nxt.startswith("#EXTVLCOPT:"):
                    opt = nxt.split(":", 1)[1].strip()
                    if opt.lower().startswith("http-user-agent="):
                        vlc_headers["User-Agent"] = opt.split("=", 1)[1].strip()
                    elif opt.lower().startswith("http-referrer="):
                        vlc_headers["Referer"] = opt.split("=", 1)[1].strip()
                elif not nxt.startswith("#") and nxt.startswith(("http://", "https://", "rtmp://", "rtsp://")):
                    stream_url = nxt.strip()
                    break
                elif nxt.startswith("#EXTINF"):
                    break
                j += 1

            if stream_url:
                clean_url, req_headers = split_pipe_url(stream_url, vlc_headers)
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
                region_raw = (attrs.get("tvg-region") or attrs.get("tvg-country") or "").strip()
                logo = attrs.get("tvg-logo", "").strip()

                region, state, language = detect_location_and_language(
                    geo, region_raw, name_eng, tvg_name_ta, group_title, clean_url, logo, attrs
                )

                entry = {
                    "state": state,
                    "language": language,
                    "tvg_name_ta": tvg_name_ta,
                    "name_eng": name_eng or tvg_name_ta,
                    "group_title": group_title,
                    "region": region,
                    "logo": logo,
                    "url": clean_url,
                    "status": "active",
                    "active": True,
                }
                if req_headers:
                    entry["http_headers"] = req_headers
                channels.append(entry)
            i = j + 1
        else:
            i += 1
    return channels


def extract_json_entries(content: str, geo: OnlineGeoResolver) -> list[dict]:
    """url / stream_url / streamUrl / link / src என எந்த JSON ஃபார்மேட்டையும் படிக்கும்."""
    channels = []
    decoder = json.JSONDecoder()
    idx = 0
    n = len(content)
    while idx < n:
        if content[idx] in "[{":
            try:
                obj, end = decoder.raw_decode(content, idx)
                if isinstance(obj, list):
                    items = obj
                elif isinstance(obj, dict):
                    items = obj.get("channels") or obj.get("items") or obj.get("data") or [obj]
                else:
                    items = []

                for item in items:
                    if not isinstance(item, dict):
                        continue
                    raw_url = (
                        item.get("url")
                        or item.get("stream_url")
                        or item.get("streamUrl")
                        or item.get("link")
                        or item.get("src")
                        or ""
                    ).strip()
                    if not raw_url:
                        continue

                    clean_url, req_headers = split_pipe_url(raw_url, item.get("http_headers") or {})
                    name_eng = (
                        item.get("name_eng")
                        or item.get("name")
                        or item.get("title")
                        or item.get("channel_name")
                        or ""
                    ).strip()
                    tvg_name_ta = (item.get("tvg_name_ta") or name_eng).strip()
                    group_title = (item.get("group_title") or item.get("category") or item.get("group") or "PLC").strip()
                    region_raw = (item.get("region") or item.get("district") or item.get("country") or "").strip()
                    logo = (item.get("logo") or item.get("tvg_logo") or item.get("icon") or "").strip()

                    region, state, language = detect_location_and_language(
                        geo, region_raw, name_eng, tvg_name_ta, group_title, clean_url, logo, {},
                        item.get("state", ""), item.get("language", "")
                    )
                    entry = {
                        "state": state,
                        "language": language,
                        "tvg_name_ta": tvg_name_ta,
                        "name_eng": name_eng or tvg_name_ta,
                        "group_title": group_title,
                        "region": region,
                        "logo": logo,
                        "url": clean_url,
                        "status": item.get("status", "active"),
                        "active": item.get("active", True),
                    }
                    if req_headers:
                        entry["http_headers"] = req_headers
                    channels.append(entry)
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
    if primary.get("region") == GENERAL_REGION_LABEL and dup.get("region") != GENERAL_REGION_LABEL:
        primary["region"] = dup["region"]
        primary["state"] = dup["state"]
        primary["language"] = dup["language"]
    if not primary.get("http_headers") and dup.get("http_headers"):
        primary["http_headers"] = dup["http_headers"]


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
        print(f"  - {lang_slug}.json: {len(items)} channels")


if __name__ == "__main__":
    main()
