"""Whether a decision's jurisdiction is in the European Union (#1167).

The decision context's jurisdiction is free text in any language, so a name
is recognised in the languages of the report menu, in Italian and in the
country's own language. Every part of the field has to be in the EU: "France
and the United States", "Europe" and "outside the EU" are not.
"""

from __future__ import annotations

import re
import unicodedata

# Each EU country, then the EU itself.
_EU_NAMES = (
    "austria|奥地利|奧地利|オーストリア|오스트리아|österreich|autriche|áustria|австрия|النمسا|ऑस्ट्रिया",
    "belgium|比利时|比利時|ベルギー|벨기에|belgien|bélgica|belgique|belgio|бельгия|بلجيكا|बेल्जियम|"
    "belgië",
    "bulgaria|保加利亚|保加利亞|ブルガリア|불가리아|bulgarien|bulgarie|bulgária|болгария|بلغاريا|"
    "बुल्गारिया|българия",
    "croatia|克罗地亚|克羅埃西亞|クロアチア|크로아티아|kroatien|croacia|croatie|croazia|croácia|хорватия|"
    "كرواتيا|क्रोएशिया|hrvatska",
    "cyprus|塞浦路斯|賽普勒斯|キプロス|키프로스|zypern|chipre|chypre|cipro|кипр|قبرص|साइप्रस|κύπρος",
    "czechia|捷克|チェコ|체코|tschechien|chequia|tchéquie|cechia|tchéquia|chéquia|чехия|التشيك|"
    "चेकिया|česko|czech republic|tschechische republik|république tchèque|república checa|"
    "repubblica ceca|捷克共和国",
    "denmark|丹麦|丹麥|デンマーク|덴마크|dänemark|dinamarca|danemark|danimarca|дания|الدانمرك|"
    "डेनमार्क|danmark",
    "estonia|爱沙尼亚|愛沙尼亞|エストニア|에스토니아|estland|estonie|estônia|estónia|эстония|إستونيا|"
    "एस्टोनिया|eesti",
    "finland|芬兰|芬蘭|フィンランド|핀란드|finnland|finlandia|finlande|finlândia|финляндия|فنلندا|"
    "फ़िनलैंड|suomi",
    "france|法国|法國|フランス|프랑스|frankreich|francia|frança|франция|فرنسا|फ़्रांस|फ्रांस",
    "germany|德国|德國|ドイツ|독일|deutschland|alemania|allemagne|germania|alemanha|германия|"
    "ألمانيا|जर्मनी",
    "greece|希腊|希臘|ギリシャ|그리스|griechenland|grecia|grèce|grécia|греция|اليونان|यूनान|ελλάδα",
    "hungary|匈牙利|ハンガリー|헝가리|ungarn|hungría|hongrie|ungheria|hungria|венгрия|هنغاريا|हंगरी|"
    "magyarország",
    "ireland|爱尔兰|愛爾蘭|アイルランド|아일랜드|irland|irlanda|irlande|ирландия|أيرلندا|आयरलैंड|éire|"
    "republic of ireland|eire",
    "italy|意大利|義大利|イタリア|이탈리아|italien|italia|italie|itália|италия|إيطاليا|इटली",
    "latvia|拉脱维亚|拉脫維亞|ラトビア|라트비아|lettland|letonia|lettonie|lettonia|letônia|letónia|латвия|"
    "لاتفيا|लातविया|latvija",
    "lithuania|立陶宛|リトアニア|리투아니아|litauen|lituania|lituanie|lituânia|литва|ليتوانيا|"
    "लिथुआनिया|lietuva",
    "luxembourg|卢森堡|盧森堡|ルクセンブルク|룩셈부르크|luxemburg|luxemburgo|lussemburgo|люксембург|"
    "لوكسمبورغ|लग्ज़मबर्ग",
    "malta|马耳他|馬爾他|マルタ|몰타|malte|мальта|مالطا|माल्टा",
    "netherlands|荷兰|荷蘭|オランダ|네덜란드|niederlande|países bajos|pays-bas|paesi bassi|"
    "países baixos|нидерланды|هولندا|नीदरलैंड|nederland|holland",
    "poland|波兰|波蘭|ポーランド|폴란드|polen|polonia|pologne|polônia|polónia|польша|بولندا|पोलैंड|"
    "polska",
    "portugal|葡萄牙|ポルトガル|포르투갈|portogallo|португалия|البرتغال|पुर्तगाल",
    "romania|罗马尼亚|羅馬尼亞|ルーマニア|루마니아|rumänien|rumanía|roumanie|romênia|roménia|румыния|"
    "رومانيا|रोमानिया|românia",
    "slovakia|斯洛伐克|スロバキア|슬로바키아|slowakei|eslovaquia|slovaquie|slovacchia|eslováquia|"
    "словакия|سلوفاكيا|स्लोवाकिया|slovensko",
    "slovenia|斯洛文尼亚|斯洛維尼亞|スロベニア|슬로베니아|slowenien|eslovenia|slovénie|eslovênia|eslovénia|"
    "словения|سلوفينيا|स्लोवेनिया|slovenija",
    "spain|西班牙|スペイン|스페인|spanien|españa|espagne|spagna|espanha|испания|إسبانيا|स्पेन",
    "sweden|瑞典|スウェーデン|스웨덴|schweden|suecia|suède|svezia|suécia|швеция|السويد|स्वीडन|"
    "sverige",
    "european union|欧盟|歐盟|欧州連合|유럽 연합|europäische union|unión europea|union européenne|"
    "unione europea|união europeia|европейский союз|الاتحاد الأوروبي|यूरोपीय संघ|eu|e.u|"
    "ue|ес|欧洲联盟|유럽연합",
)


def _normalise(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


_NAMES: frozenset[str] = frozenset(
    _normalise(name) for group in _EU_NAMES for name in group.split("|")
)

# Parts of the field: split at punctuation and at "and" in English, French,
# German and Spanish. "Pays-Bas" keeps its hyphen.
_SEPARATORS = re.compile(r"[,;/()\[\]、，；（）&+]|\s(?:and|et|und|y)\s")
# An article at the start of a part: "the Netherlands", "l'Allemagne", "la France".
# Every article but l' needs a space after it, so "Latvia" and "Lettonie" keep
# their first letters.
_ARTICLE = re.compile(r"^(?:(?:the|la|le|les|el|los|las|il|lo|der|die|das)\s+|l['’]\s*)")


def _parts(text: str) -> list[str]:
    parts = []
    for raw in _SEPARATORS.split(f" {_normalise(text)} "):
        part = _ARTICLE.sub("", raw.strip()).strip(" .")
        if part:
            parts.append(part)
    return parts


def is_eu_jurisdiction(jurisdiction: str | None) -> bool:
    """Whether every part of the jurisdiction names the EU or an EU country."""
    if not jurisdiction:
        return False
    parts = _parts(jurisdiction)
    return bool(parts) and all(part in _NAMES for part in parts)
