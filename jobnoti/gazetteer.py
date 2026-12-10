"""Place names that job postings write without a state or country ("Arlington", "Fairfax County",
"Bengaluru"). Used by places.py only when a place has no state and no country of its own.

US_CITIES: city -> state codes. More than one code means the name is shared ("Arlington" is in VA,
TX and MA): a profile asking for any of them matches, and the Claude rating sees the real location.
AMBIGUOUS_ABROAD: US names that are also well-known cities abroad; they count for their states but not
as "in the US" for a profile that asks for US jobs.
WORLD_CITIES: cities abroad, so "London" alone is known to be outside the US.
"""
from __future__ import annotations


def _table(text: str) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    entries: list[str] = []
    for raw in text.strip().splitlines():
        line = raw.split("#")[0].rstrip()
        if not line.strip():
            continue
        if raw[:1].isspace() and entries:
            entries[-1] += ", " + line.strip()  # continuation of the previous state's line
        else:
            entries.append(line.strip())
    for line in entries:
        states, _, names = line.partition(":")
        codes = tuple(s.strip() for s in states.split("/") if s.strip())
        for name in names.split(","):
            n = name.strip().lower()
            if n:
                out[n] = tuple(dict.fromkeys(out.get(n, ()) + codes))
    return out


# "STATES: city, city, ..." (several states: the name exists in each)
US_CITIES = _table("""
VA: alexandria, annandale, ashburn, ballston, burke, centreville, chantilly, clifton, crystal city, dulles,
    dumfries, fairfax, fairfax station, falls church, fort belvoir, fort myer, front royal, gainesville va,
    great falls, haymarket, herndon, lorton, manassas, manassas park, mclean, merrifield, national landing,
    oakton, pentagon city, potomac yard, purcellville, quantico, reston, rosslyn, south riding, sterling,
    tysons, tysons corner, vienna va, warrenton, woodbridge, leesburg, bristow, nokesville, triangle, stafford,
    fredericksburg, king george, dahlgren, spotsylvania, culpeper, winchester, berryville, middleburg,
    lansdowne, brambleton, aldie, south riding, springfield va, langley, langley afb, fort eustis,
    richmond, glen allen, henrico, short pump, chesterfield, midlothian, mechanicsville, ashland, petersburg,
    colonial heights, hopewell, fort lee, fort gregg-adams, charlottesville, harrisonburg, staunton,
    waynesboro, lynchburg, roanoke, salem va, blacksburg, christiansburg, radford, norfolk, virginia beach,
    chesapeake, portsmouth va, suffolk, hampton, newport news, williamsburg, yorktown, danville, martinsville,
    abingdon, wallops island, chincoteague, dam neck, little creek, oceana, wise, galax, marion, wytheville,
    pulaski, south boston, farmville, emporia, kilmarnock, west point, gloucester, smithfield
MD: aberdeen proving ground, adelphi, andrews afb, annapolis, annapolis junction, arnold, beltsville,
    bethesda, bowie, chevy chase, clarksburg, college park, columbia md, crofton, cumberland, easton,
    edgewood, elkridge, ellicott city, fort detrick, fort meade, fort george g meade, fort george g. meade,
    frederick, gaithersburg, germantown, glen burnie, greenbelt, hagerstown, hanover md, hunt valley,
    hyattsville, indian head, joint base andrews, kensington, lanham, largo, laurel, lexington park,
    linthicum, linthicum heights, north bethesda, odenton, owings mills, patuxent river, potomac,
    riverdale, rockville, salisbury, severn, severna park, silver spring, suitland, takoma park,
    towson, upper marlboro, waldorf, white oak, white marsh, baltimore, catonsville, bel air,
    aberdeen md, california md, landover, capitol heights, camp springs, oxon hill,
    national harbor, st. inigoes, solomons, prince frederick, westminster, pikesville, timonium,
    cockeysville, sparks, halethorpe, dundalk, essex, middle river, gwynn oak, woodlawn, windsor mill,
    jessup, savage, fulton, clarksville, burtonsville, olney, derwood, boyds, poolesville, damascus,
    mount airy, ijamsville, urbana, brunswick, emmitsburg, thurmont
DC: washington dc, washington d.c., washington, d.c., district of columbia, navy yard, capitol hill,
    foggy bottom, georgetown dc, anacostia, joint base anacostia-bolling, bolling afb, fort mcnair
VA/TX/MA: arlington
VA/IL/MO/MA/OH/OR: springfield
MD/SC/MO: columbia
SC: columbia sc
MO: columbia mo
SC: greenville sc, charleston sc, spartanburg, rock hill, myrtle beach
VA/NY/IL/IN: vienna
VA/TN: bristol
NC: raleigh, durham, chapel hill, research triangle park, rtp, cary, morrisville, apex, charlotte,
    greensboro, winston-salem, wilmington nc, fayetteville nc, fort liberty, fort bragg, asheville,
    high point, concord nc, huntersville, mooresville, wake forest, holly springs
NY: new york, new york city, nyc, manhattan, brooklyn, queens, bronx, staten island, long island city,
    albany, buffalo, rochester ny, syracuse, ithaca, white plains, yonkers, armonk, purchase, tarrytown,
    poughkeepsie, binghamton, utica, rome ny, melville, hauppauge, garden city, uniondale, jericho, mineola,
    brentwood ny, ronkonkoma, bethpage, rye brook, sleepy hollow, schenectady, troy ny
NJ: newark, jersey city, hoboken, princeton, new brunswick, edison, piscataway, parsippany, morristown,
    bridgewater, basking ridge, holmdel, red bank, iselin, woodbridge nj, secaucus, paramus, trenton,
    camden, cherry hill, mount laurel, moorestown, whippany, florham park, berkeley heights, murray hill,
    somerset, warren nj, princeton junction, lawrenceville nj, plainsboro, fort monmouth, picatinny arsenal,
    eatontown, wall township, mahwah, montvale, weehawken, harrison nj, east hanover, madison nj
PA: philadelphia, pittsburgh, harrisburg, allentown, bethlehem, king of prussia, malvern, wayne pa,
    conshohocken, blue bell, horsham, fort washington, radnor, chesterbrook, exton, west chester,
    lancaster pa, york pa, reading pa, scranton, wilkes-barre, erie, state college, mechanicsburg,
    camp hill, carlisle, chambersburg, new cumberland, warrendale, cranberry township, canonsburg
MA: boston, cambridge ma, somerville, waltham, burlington ma, lexington ma, bedford ma, woburn,
    quincy ma, framingham, natick, needham, newton ma, wellesley, worcester, marlborough, maynard,
    andover, north andover, lowell, chelmsford, billerica, tewksbury, westford, littleton ma, acton,
    hanscom afb, braintree, canton ma, norwood, foxborough, mansfield ma, springfield ma, pittsfield
CT: hartford, stamford, new haven, norwalk, greenwich, groton, waterbury, bridgeport, danbury, windsor ct,
    east hartford, farmington ct, wallingford, shelton, new london, middletown ct, wethersfield, bloomfield ct
RI: providence, newport ri, warwick ri
NH: nashua, manchester nh, portsmouth nh, concord nh, merrimack
VT: burlington vt
ME: portland me
GA: atlanta, alpharetta, marietta, sandy springs, duluth ga, norcross, peachtree corners, dunwoody,
    kennesaw, lawrenceville ga, savannah, augusta, fort gordon, fort eisenhower, columbus ga, macon,
    warner robins, robins afb, athens ga, roswell ga, johns creek, buford, smyrna ga, cumming
FL: miami, orlando, tampa, jacksonville, tallahassee, fort lauderdale, boca raton, west palm beach,
    palm beach gardens, st. petersburg, saint petersburg, clearwater, sarasota, melbourne fl, palm bay,
    cape canaveral, kennedy space center, titusville, cocoa beach, pensacola, eglin afb, fort walton beach,
    niceville, panama city, gainesville fl, lakeland, doral, coral gables, sunrise, plantation, weston,
    miramar, hollywood fl, deerfield beach, jupiter, naples, fort myers, daytona beach, ocala, lake mary,
    heathrow, maitland, winter park, sanford, oviedo, kissimmee, macdill afb, brandon, riverview
TX: austin, dallas, houston, san antonio, fort worth, plano, irving, frisco, richardson, addison, carrollton,
    the woodlands, sugar land, katy, round rock, cedar park, georgetown tx, el paso, corpus christi, lubbock,
    killeen, fort hood, fort cavazos, college station, waco, mckinney, allen tx, garland, denton, grand prairie,
    lewisville, coppell, southlake, westlake tx, spring tx, pasadena tx, league city, webster tx,
    clear lake, san marcos, new braunfels, midland, odessa, amarillo, tyler, beaumont, laredo, brownsville,
    harlingen, mcallen, abilene, wichita falls, temple tx
IL: chicago, naperville, schaumburg, oak brook, evanston, rosemont, deerfield, northbrook, lake forest,
    lincolnshire, itasca, downers grove, lisle, aurora il, joliet, elgin, peoria, champaign, urbana il,
    bloomington il, rockford, moline, rock island, scott afb, o'fallon il, hoffman estates, vernon hills,
    mettawa, libertyville, glenview, skokie, des plaines, oakbrook terrace, warrenville, wood dale
OH: columbus, cleveland, cincinnati, dayton, akron, toledo, wright-patterson afb, wright patterson afb,
    beavercreek, fairborn, mason, west chester oh, dublin oh, westerville, worthington, hilliard,
    independence oh, mayfield heights, beachwood, strongsville, canton oh, youngstown, sandusky
MI: detroit, ann arbor, dearborn, troy mi, southfield, novi, livonia, auburn hills, warren mi, sterling heights,
    farmington hills, grand rapids, lansing, east lansing, kalamazoo, flint, midland mi, pontiac
IN: indianapolis, carmel in, fishers, fort wayne, evansville, south bend, west lafayette, bloomington in
MN: minneapolis, saint paul, st. paul, st paul, bloomington mn, eden prairie, eagan, plymouth mn, minnetonka,
    rochester mn, maple grove, edina
WI: milwaukee, madison, madison wi, green bay, waukesha, brookfield wi
IA: des moines, cedar rapids, iowa city, west des moines, ankeny
MO: st. louis, saint louis, st louis, chesterfield mo, clayton mo, creve coeur
MO/KS: kansas city
KS: overland park, olathe, lenexa, leawood, lawrence ks, wichita, topeka, fort leavenworth
NE: omaha, lincoln ne, offutt afb, bellevue ne
CO: denver, boulder, colorado springs, aurora co, lakewood co, englewood co, greenwood village,
    centennial, littleton co, broomfield, louisville co, westminster co, golden, fort collins, longmont,
    lone tree, highlands ranch, peterson sfb, peterson afb, schriever sfb, buckley sfb, fort carson
UT: salt lake city, lehi, provo, orem, draper, sandy ut, south jordan, ogden, hill afb, layton, american fork
AZ: phoenix, scottsdale, tempe, chandler, mesa, gilbert, glendale az, peoria az, tucson, sierra vista,
    fort huachuca, yuma, flagstaff
NM: albuquerque, santa fe, los alamos, las cruces, kirtland afb, white sands
NV: las vegas, henderson, reno, carson city, nellis afb, sparks nv
CA: los angeles, san francisco, san diego, san jose, oakland, sacramento, palo alto, mountain view, sunnyvale,
    santa clara, cupertino, menlo park, redwood city, san mateo, foster city, burlingame, south san francisco,
    fremont, milpitas, pleasanton, san ramon, walnut creek, emeryville, berkeley, irvine, newport beach,
    costa mesa, santa ana, anaheim, orange ca, huntington beach, long beach, torrance, el segundo,
    manhattan beach, culver city, santa monica, venice, playa vista, marina del rey, pasadena, burbank,
    glendale, glendale ca, woodland hills, thousand oaks, westlake village, ventura, oxnard, camarillo,
    point mugu, port hueneme, santa barbara, goleta, san luis obispo, vandenberg sfb, vandenberg afb, lompoc,
    bakersfield, fresno, riverside, san bernardino, ontario ca, rancho cucamonga, temecula, carlsbad,
    oceanside, escondido, la jolla, sorrento valley, chula vista, el cajon, san marcos ca, poway,
    rancho bernardino, rancho bernardo, edwards afb, china lake, ridgecrest, palmdale, lancaster ca,
    mojave, beale afb, travis afb, monterey, santa cruz, scotts valley, los gatos, campbell, san bruno,
    hayward, livermore, dublin ca, concord ca, richmond ca, roseville, folsom, rancho cordova, davis,
    stockton, modesto, chico, redding, eureka, napa, sonoma, santa rosa, petaluma, novato, san rafael,
    seal beach, cypress ca, fullerton, brea, lake forest ca, mission viejo, aliso viejo, laguna hills,
    san clemente, redondo beach, hawthorne, gardena, carson, inglewood, sherman oaks, van nuys, chatsworth,
    calabasas, valencia, santa clarita, simi valley, moorpark, alameda, san leandro, union city,
    newark ca, belmont, san carlos, brisbane ca, daly city, los altos, saratoga, morgan hill, gilroy,
    bay area, silicon valley, sf, sf bay area, san francisco bay area
WA: seattle, bellevue, redmond, kirkland, bothell, everett, tacoma, renton, issaquah, spokane,
    olympia, vancouver wa, lynnwood, kent wa, federal way, joint base lewis-mcchord, bremerton, silverdale,
    bangor wa, oak harbor, richland, kennewick, pasco, walla walla, bellingham, puyallup, woodinville
OR: portland, portland or, beaverton, hillsboro, lake oswego, tigard, salem or, eugene, corvallis, bend
ID: boise, meridian id, nampa, idaho falls, pocatello, coeur d'alene
MT: billings, missoula, bozeman, helena
AK: anchorage, fairbanks, juneau, joint base elmendorf-richardson
HI: honolulu, pearl harbor, joint base pearl harbor-hickam, kapolei, hilo, kailua
TN: nashville, franklin tn, brentwood tn, murfreesboro, memphis, knoxville, chattanooga, oak ridge,
    clarksville tn, johnson city, kingsport
KY: louisville, lexington ky, frankfort ky, bowling green, fort campbell, fort knox, covington ky, florence ky
AL: huntsville, birmingham al, montgomery, mobile, madison al, redstone arsenal, auburn al, tuscaloosa,
    dothan, fort novosel, fort rucker, maxwell afb
MS: jackson ms, gulfport, biloxi, keesler afb, columbus ms, stennis space center
LA: new orleans, baton rouge, lafayette la, shreveport, bossier city, barksdale afb, lake charles
AR: little rock, fayetteville ar, bentonville, rogers ar, springdale ar, fort smith, conway ar
OK: oklahoma city, tulsa, norman, tinker afb, lawton, fort sill, edmond, broken arrow, stillwater
WV: charleston wv, morgantown, huntington wv, clarksburg wv, fairmont, martinsburg, bridgeport wv
DE: wilmington de, newark de, dover de, dover afb, new castle
ND: fargo, bismarck, grand forks, minot
SD: sioux falls, rapid city, ellsworth afb
WY: cheyenne, casper, laramie, f.e. warren afb, warren afb
PR: san juan, san juan pr, bayamon, carolina pr, ponce, mayaguez, aguadilla
WA: washington, washington state   # bare "Washington" could be DC or the state
""")

# Counties: "<name> County" written without a state.
US_COUNTIES = _table("""
VA: fairfax, loudoun, prince william, arlington, stafford, spotsylvania, henrico, chesterfield, hanover,
    fauquier, culpeper, frederick va, albemarle, james city, york va, montgomery va, roanoke
MD: montgomery, prince george's, prince georges, howard, anne arundel, baltimore, harford, charles,
    st. mary's, st marys, calvert, carroll, frederick, washington md, cecil
DC: district of columbia
VA/MD: frederick
""")

# US names that are also major cities abroad: they set the state, but do not prove "in the US".
AMBIGUOUS_ABROAD = {"vienna", "cambridge", "durham", "bristol", "dublin", "athens", "birmingham",
                    "manchester", "melbourne", "victoria", "kingston", "hamilton", "london", "windsor", "waterloo",
                    "paris", "rome", "berlin", "naples", "plymouth", "newcastle", "perth", "santiago", "valencia",
                    "toledo", "cordoba", "florence"}

WORLD_CITIES = set("""
london toronto vancouver montreal montréal ottawa calgary edmonton winnipeg quebec québec mississauga markham
waterloo kitchener halifax victoria bc burnaby surrey richmond bc
bangalore bengaluru hyderabad pune chennai mumbai bombay delhi new delhi gurgaon gurugram noida kolkata ahmedabad
kochi cochin trivandrum thiruvananthapuram coimbatore jaipur chandigarh indore mohali nagpur vadodara mysore mysuru
dublin cork galway limerick belfast edinburgh glasgow manchester birmingham uk leeds liverpool bristol uk
cambridge uk oxford reading uk sheffield nottingham newcastle upon tyne cardiff aberdeen uk
berlin munich münchen hamburg frankfurt cologne köln stuttgart düsseldorf dusseldorf leipzig dresden nuremberg
paris lyon marseille toulouse nice lille bordeaux grenoble sophia antipolis nantes
amsterdam rotterdam eindhoven utrecht the hague delft brussels antwerp ghent leuven luxembourg
zurich zürich geneva genève basel lausanne bern madrid barcelona valencia spain seville malaga málaga bilbao
lisbon lisboa porto braga milan milano rome roma turin torino bologna naples italy
warsaw krakow kraków wroclaw wrocław gdansk gdańsk poznan poznań lodz łódź katowice
prague brno budapest bucharest cluj cluj-napoca iasi iași timisoara timișoara sofia plovdiv belgrade novi sad zagreb
ljubljana bratislava kyiv kiev lviv kharkiv dnipro odesa tallinn riga vilnius minsk
stockholm gothenburg göteborg malmö malmo copenhagen aarhus oslo bergen helsinki espoo tampere oulu reykjavik
vienna austria graz linz athens greece thessaloniki istanbul ankara izmir
tel aviv tel aviv-yafo haifa jerusalem herzliya petah tikva ra'anana raanana beersheba netanya yokneam
dubai abu dhabi riyadh jeddah doha kuwait city manama muscat amman beirut cairo casablanca tunis
lagos abuja nairobi kigali accra cape town johannesburg pretoria durban
singapore tokyo osaka kyoto yokohama nagoya fukuoka seoul busan beijing shanghai shenzhen guangzhou hangzhou
chengdu nanjing suzhou wuhan xi'an xian hong kong taipei hsinchu taichung kaohsiung macau
sydney melbourne australia brisbane perth australia adelaide canberra gold coast auckland wellington christchurch
são paulo sao paulo rio de janeiro belo horizonte curitiba porto alegre florianópolis florianopolis recife campinas
buenos aires córdoba cordoba argentina rosario santiago chile bogotá bogota medellín medellin cali barranquilla
lima quito guayaquil montevideo asunción asuncion caracas panama city panama san josé costa rica san jose costa rica
mexico city ciudad de méxico cdmx guadalajara monterrey tijuana querétaro queretaro mérida merida puebla león leon
manila makati taguig cebu cebu city quezon city davao kuala lumpur penang cyberjaya johor bahru jakarta bandung
surabaya bangkok chiang mai ho chi minh city saigon hanoi da nang phnom penh dhaka karachi lahore islamabad
colombo kathmandu
""".replace("\n", " ").split(" ")) - {""}
# Multi-word world cities (the set above is split on spaces).
WORLD_CITIES |= {
    "new delhi", "the hague", "sophia antipolis", "tel aviv", "tel aviv-yafo", "petah tikva", "abu dhabi", "kuwait city",
    "cape town", "hong kong", "gold coast", "são paulo", "sao paulo", "rio de janeiro", "belo horizonte", "porto alegre",
    "buenos aires", "santiago chile", "panama city panama", "san josé costa rica", "san jose costa rica", "mexico city",
    "ciudad de méxico", "kuala lumpur", "johor bahru", "chiang mai", "ho chi minh city", "da nang", "phnom penh",
    "quezon city", "cebu city", "cluj-napoca", "novi sad", "newcastle upon tyne", "victoria bc", "richmond bc",
    "reading uk", "cambridge uk", "birmingham uk", "bristol uk", "aberdeen uk", "valencia spain", "naples italy",
    "vienna austria", "athens greece", "melbourne australia", "perth australia", "cordoba argentina",
}
# Single words that are also common English words or US places: never taken as a city abroad alone.
WORLD_CITIES -= {"reading", "nice", "surrey", "victoria", "richmond", "cambridge", "birmingham", "bristol",
                 "aberdeen", "valencia", "naples", "vienna", "athens", "melbourne", "perth", "cordoba", "leon",
                 "panama", "city", "costa", "rica", "san", "new", "the", "upon", "tyne", "uk", "bc", "chile",
                 "argentina", "austria", "greece", "australia", "spain", "italy", "de", "rio", "janeiro", "paulo",
                 "são", "sao", "hague", "aviv", "tel", "abu", "dhabi", "cape", "town", "hong", "kong", "gold",
                 "coast", "kuala", "lumpur", "chi", "minh", "ho", "da", "nang", "phnom", "penh", "quezon", "cebu",
                 "novi", "sad", "kuwait", "petah", "tikva", "belo", "horizonte", "porto", "alegre", "buenos", "aires",
                 "méxico", "ciudad", "mexico", "chiang", "mai", "johor", "bahru", "yafo", "sophia", "antipolis",
                 "delhi", "josé", "jose"}
