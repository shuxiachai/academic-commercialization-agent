"""The credibility notes source_pipeline.py writes, in Chinese, for a Chinese report.

A reference entry's note ("Rationale: ...") is its source's credibility_reason,
which source_pipeline.py writes in English. A note is built from parts: a
sentence for the source, and prefixes and suffixes added later (a brief
abstract, the stale-market warning, the Google Patents applicant caveat). A
note is shown in Chinese only when every part of it is in this table; a note
with any unknown part, such as one an older run wrote, is shown as written
rather than half translated. tests/test_report_display.py lists the notes
source_pipeline.py writes and fails when one has no entry here.
"""

from __future__ import annotations

import re

_ZERO_CITATIONS_ZH = "被引 0 次——请审慎对待其结论，建议独立佐证。"
_ZERO_CITATIONS_TW = "被引 0 次——請審慎對待其結論，建議獨立佐證。"

# (English part, Simplified Chinese part, Traditional Chinese part). Numbers,
# names, DOIs and hosts are kept as captured. "citations?" matches the
# "1 citations" saved before #949 as well as the "1 citation" written since.
_PARTS: tuple[tuple[str, str, str], ...] = (
    # Crossref
    (r"DOI, title, and topic matched; evidence summary uses Crossref abstract\.",
     "DOI、标题和主题均匹配；证据摘要取自 Crossref 摘要。",
     "DOI、標題與主題皆相符；證據摘要取自 Crossref 摘要。"),
    (r"DOI, title, and topic matched; evidence summary uses DOI-consistent search snippet\.",
     "DOI、标题和主题均匹配；证据摘要取自与 DOI 一致的搜索摘要。",
     "DOI、標題與主題皆相符；證據摘要取自與 DOI 一致的搜尋摘要。"),
    (r"0 citations (?P<years>\d+) years? after publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {years} 年后" + _ZERO_CITATIONS_ZH,
     "發表 {years} 年後" + _ZERO_CITATIONS_TW),
    (r"0 citations (?P<days>\d+) days? after publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {days} 天后" + _ZERO_CITATIONS_ZH,
     "發表 {days} 天後" + _ZERO_CITATIONS_TW),
    (r"0 citations after (?P<days>\d+)d since publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {days} 天后" + _ZERO_CITATIONS_ZH,
     "發表 {days} 天後" + _ZERO_CITATIONS_TW),
    (r"0 citations after publication date unknown — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表日期不详，" + _ZERO_CITATIONS_ZH,
     "發表日期不詳，" + _ZERO_CITATIONS_TW),
    (r"Publisher '(?P<publisher>.+?)' appears on predatory/low-quality journal lists\. "
     r"Findings should not be cited without independent corroboration\.",
     "出版方“{publisher}”被列入掠夺性/低质量期刊名单。未经独立佐证不应引用其结论。",
     "出版商「{publisher}」列於掠奪性／低品質期刊名單。未經獨立佐證前不應引用其結論。"),
    (r"Publisher '(?P<publisher>.+?)' operates legitimate journals but is flagged for "
     r"volume/speed issues; verify the specific journal's impact factor\.",
     "出版方“{publisher}”经营正规期刊，但因发文量/速度问题被标记；请核实具体期刊的影响因子。",
     "出版商「{publisher}」經營正規期刊，但因發文量／速度問題受到標記；請核實具體期刊的影響因子。"),
    # OpenAlex and Semantic Scholar
    (r"(?P<index>OpenAlex|Semantic Scholar) record: DOI resolves; journal record "
     r"\(peer-review status not independently verified\)",
     "{index} 记录：DOI 可解析；期刊记录（同行评审状态未经独立核实）",
     "{index} 紀錄：DOI 可解析；期刊紀錄（同儕審查狀態未經獨立核實）"),
    (r", (?P<count>[\d,]+) citations?\.",
     "，被引 {count} 次。",
     "，被引 {count} 次。"),
    (r"(?P<count>[\d,]+) citations? \((?P<index>OpenAlex|Semantic Scholar)\)\.",
     "{index} 统计被引 {count} 次。",
     "{index} 統計被引 {count} 次。"),
    (r"Brief evidence summary — detailed findings may be limited\.",
     "证据摘要简短——详细结论可能有限。",
     "證據摘要簡短——詳細結論可能有限。"),
    (r"Newly published \((?P<days>\d+) days? ago\); 0 citations is expected, not a quality signal\.",
     "新近发表（{days} 天前）；被引 0 次属正常，并非质量信号。",
     "近期發表（{days} 天前）；被引 0 次屬正常現象，並非品質訊號。"),
    (r"Newly published \((?P<days>\d+)d ago\); 0 citations is expected, not a quality signal\.",
     "新近发表（{days} 天前）；被引 0 次属正常，并非质量信号。",
     "近期發表（{days} 天前）；被引 0 次屬正常現象，並非品質訊號。"),
    # arXiv
    (r"arXiv preprint that also carries a DOI \((?P<doi>.+?)\), which usually means a journal version "
     r"exists — but the DOI alone does not establish that, and the text indexed here is the preprint\.",
     "带有 DOI（{doi}）的 arXiv 预印本，这通常意味着存在期刊版本——但仅凭 DOI 无法确认，且此处索引的是预印本文本。",
     "附有 DOI（{doi}）的 arXiv 預印本，這通常表示存在期刊版本——但僅憑 DOI 無法確認，且此處索引的是預印本內容。"),
    (r"arXiv preprint — not yet peer-reviewed; corroborate with published literature before citing "
     r"as definitive\.",
     "arXiv 预印本——尚未经同行评审；作为定论引用前，请以已发表文献佐证。",
     "arXiv 預印本——尚未經同儕審查；作為定論引用前，請以已發表文獻佐證。"),
    (r"Brief abstract\.",
     "摘要简短。",
     "摘要簡短。"),
    # PubMed
    (r"Indexed in PubMed \((?P<journal>.+?)\)\. Indexing covers editorials, letters and comments as "
     r"well as research articles, so it does not by itself establish that this record was peer reviewed\.",
     "已被 PubMed 收录（{journal}）。收录范围除研究论文外还包括社论、读者来信和评论，因此收录本身不能证明该记录经过同行评审。",
     "已收錄於 PubMed（{journal}）。收錄範圍除研究論文外，亦包含社論、讀者來信與評論，因此收錄本身無法證明該紀錄經過同儕審查。"),
    (r"Brief evidence summary\.",
     "证据摘要简短。",
     "證據摘要簡短。"),
    # Preprints and repository deposits
    (r"General-purpose repository deposit \((?P<name>.+?)\): no editorial screening or peer review; "
     r"citations: (?P<count>[\d,]+)\. Do not rely on it for material conclusions without independent "
     r"corroboration\.",
     "通用存储库存档（{name}）：未经编辑筛选或同行评审；被引 {count} 次。未经独立佐证，请勿据此得出重要结论。",
     "通用儲存庫存檔（{name}）：未經編輯篩選或同儕審查；被引 {count} 次。未經獨立佐證前，請勿據此得出重要結論。"),
    (r"Preprint \((?P<name>.+?)\): not peer-reviewed; citations: (?P<count>[\d,]+)\. State findings as "
     r"provisional and corroborate with published work\.",
     "预印本（{name}）：未经同行评审；被引 {count} 次。请将结论表述为初步结论，并以已发表成果佐证。",
     "預印本（{name}）：未經同儕審查；被引 {count} 次。請將結論表述為初步結果，並以已發表成果佐證。"),
    (r"Preprint copy \((?P<name>.+?)\) of a paper listed at (?P<publisher>.+?): "
     r"the linked copy is not the peer-reviewed version; citations: (?P<count>[\d,]+)\. "
     r"Check the published version before relying on it\.",
     "{name} 上的预印本，该论文另列于 {publisher}：所链接的版本不是经同行评审的版本；被引 {count} 次。"
     "依赖其结论前请核对正式发表的版本。",
     "{name} 上的預印本，該論文另列於 {publisher}：所連結的版本並非經同儕審查的版本；被引 {count} 次。"
     "依賴其結論前請核對正式發表的版本。"),
    (r"High-impact preprint: (?P<count>[\d,]+) citations \(backfilled via S2\)",
     "高影响力预印本：被引 {count} 次（经 S2 补全）",
     "高影響力預印本：被引 {count} 次（經 S2 補全）"),
    (r"Upgraded after backfill: (?P<count>[\d,]+) citations?",
     "补全后升级：被引 {count} 次",
     "補全後升級：被引 {count} 次"),
    (r"; admitted by the earlier, looser title gate only to reach the academic minimum",
     "；仅为达到学术来源最低数量，由较早、较宽松的标题门槛收录",
     "；僅為達到學術來源最低數量，由較早且較寬鬆的標題門檻收錄"),
    # Patents
    (r"Lens\.org patent record: (?P<number>.+?); applicants: (?P<applicants>.+?); year: (?P<year>.+?)\. "
     r"Legal scope requires full claim review\.",
     "Lens.org 专利记录：{number}；申请人：{applicants}；年份：{year}。法律保护范围须经完整的权利要求审查。",
     "Lens.org 專利紀錄：{number}；申請人：{applicants}；年份：{year}。法律保護範圍須經完整的請求項審查。"),
    (r"Official WIPO or EPO patent database record",
     "WIPO 或 EPO 官方专利数据库记录",
     "WIPO 或 EPO 官方專利資料庫紀錄"),
    (r"Secondary patent aggregator record; verify bibliographic and legal status against the issuing office",
     "二手专利聚合平台记录；请向授权机构核实著录信息和法律状态",
     "二手專利彙整平台紀錄；請向核發機構核實書目資訊與法律狀態"),
    (r"; publication year: (?P<year>\d+)",
     "；公开年份：{year}",
     "；公開年份：{year}"),
    (r"; legal scope still requires claim review\.",
     "；法律保护范围仍须经权利要求审查。",
     "；法律保護範圍仍須經請求項審查。"),
    (r"Applicant: as listed by Google Patents, which notes its list may be inaccurate; "
     r"not a legal title search\.",
     "申请人：依据 Google Patents 所列，该网站注明其列表可能不准确；并非法律权属检索。",
     "申請人：依據 Google Patents 所列，該網站註明其名單可能不準確；並非法律權屬檢索。"),
    # Market and other web sources
    (r"Market-estimate release carried by (?P<host>\S+?); counted as a commercial market estimate, "
     r"not as reporting or a company disclosure\.",
     "由 {host} 刊载的市场估算发布稿；计为商业市场估算，而非新闻报道或公司披露。",
     "由 {host} 刊載的市場估算新聞稿；計為商業市場估算，而非新聞報導或公司揭露資訊。"),
    (r"Stale market data \(published (?P<year>\d+)\): commercial market estimates >3 years old have "
     r"low reliability\.",
     "市场数据陈旧（发布于 {year} 年）：超过 3 年的商业市场估算可靠性低。",
     "市場資料陳舊（發布於 {year} 年）：超過 3 年的商業市場估算可靠性較低。"),
    (r"Search-result title was structurally unusable \((?P<codes>[^)]*)\); the display label contains "
     r"only the identifier from the validated official URL\.",
     "搜索结果标题结构上不可用（{codes}）；显示标签仅包含经验证官方网址中的标识符。",
     "搜尋結果標題結構無法使用（{codes}）；顯示標籤僅包含經驗證官方網址中的識別碼。"),
    (r"Encyclopedia entry \(tertiary source\): useful for named operators and deployment history; "
     r"verify each claim against the primary sources it cites\.",
     "百科条目（三级来源）：可用于了解具名运营方和部署历史；请对照其引用的一手来源逐条核实。",
     "百科條目（三級來源）：可用於了解具名營運方與部署歷程；請對照其引用的一手來源逐條核實。"),
    (r"Authoritative intergovernmental or independent research institution\.",
     "权威的政府间组织或独立研究机构。",
     "權威的政府間組織或獨立研究機構。"),
    (r"Specialist nonprofit research or advocacy organization; verify primary claims\.",
     "专业非营利研究或倡导组织；请核实一手说法。",
     "專業非營利研究或倡議組織；請核實一手說法。"),
    (r"Independent policy research institution or think tank; verify primary data sources\.",
     "独立政策研究机构或智库；请核实一手数据来源。",
     "獨立政策研究機構或智庫；請核實一手資料來源。"),
    (r"Official medicines or medical-device regulator record\.",
     "药品或医疗器械监管机构的官方记录。",
     "藥品或醫療器材監管機構的官方紀錄。"),
    (r"Official or WHO-recognised clinical-trial registry record\.",
     "官方或经 WHO 认可的临床试验注册库记录。",
     "官方或經 WHO 認可的臨床試驗登錄庫紀錄。"),
    (r"Official government source; authoritative within its stated scope\.",
     "官方政府来源；在其声明范围内具有权威性。",
     "官方政府來源；在其聲明範圍內具權威性。"),
    (r"University or academic institution; credible for research outputs, verify for commercial claims\.",
     "大学或学术机构；其研究成果可信，商业说法需核实。",
     "大學或學術機構；其研究成果可信，商業說法須核實。"),
    (r"Official standards organization or standards registry\.",
     "官方标准组织或标准登记库。",
     "官方標準組織或標準登錄庫。"),
    (r"Editorial source on the approved general-news list; verify primary claims\.",
     "列入核准综合新闻名单的编辑类来源；请核实一手说法。",
     "列入核准綜合新聞名單的編輯類來源；請核實一手說法。"),
    (r"Financial news host (?P<host>\S+?); content may be syndicated\. Hosting does not establish the "
     r"original release author or first-party company provenance\. Verify attribution and claims against "
     r"the original source\.",
     "财经新闻网站 {host}；内容可能为转载。刊载于该网站既不能确定原始发布者，也不能确定内容出自公司本身。请对照原始来源核实出处和说法。",
     "財經新聞網站 {host}；內容可能為轉載。刊載於該網站既不能確定原始發布者，也不能確認內容出自公司本身。請對照原始來源核實出處與說法。"),
    (r"Specialist trade publication; useful but not an independent primary record\.",
     "专业行业刊物；有参考价值，但不是独立的一手记录。",
     "專業產業刊物；具參考價值，但非獨立的一手紀錄。"),
    (r"Commercial market estimate with potentially proprietary methodology\.",
     "商业市场估算，其方法可能为专有方法。",
     "商業市場估算，其方法可能為專有方法。"),
    (r"Major consulting or strategy firm; verify methodology and primary data\.",
     "大型咨询或战略公司；请核实其方法和一手数据。",
     "大型顧問或策略公司；請核實其方法與一手資料。"),
    (r"Press release wire service; primary for attributed company announcements\.",
     "新闻稿发布平台；对署名的公司公告而言属一手来源。",
     "新聞稿發布平台；對具名的公司公告而言屬一手來源。"),
    (r"Company-style content candidate inferred from URL shape; ownership and first-party attribution are "
     r"unverified\. Corroborate claims at the original source\.",
     "根据网址形态推断的公司类内容候选；所有权和第一方归属均未核实。请在原始来源处佐证相关说法。",
     "依網址形態推斷的公司類內容候選；所有權與第一方歸屬均未核實。請在原始來源處佐證相關說法。"),
    (r"Organisation site \(\.org\) admitted by its URL shape: not a company, and on none of the approved "
     r"lists\. Corroborate claims at the original source\.",
     "根据网址形态收录的机构网站（.org）：不是公司，也不在任何已核准名单上。请在原始来源处佐证相关说法。",
     "依網址形態收錄的機構網站（.org）：非公司網站，亦不在任何已核准名單上。請在原始來源處佐證相關說法。"),
    (r"News-style page inferred from URL shape; the site is on none of the approved news lists, and its "
     r"publisher and ownership are unverified\. Corroborate claims at the original source\.",
     "根据网址形态推断的新闻类页面；该网站不在已核准的新闻名单上，发布方和所有权均未核实。请在原始来源处佐证相关说法。",
     "依網址形態推斷的新聞類頁面；該網站不在已核准的新聞名單上，發布方與所有權均未核實。請在原始來源處佐證相關說法。"),
    (r"The site limited the rate of requests \(HTTP 429\) when the address was checked, so the "
     r"address was not confirmed\.",
     "检查该网址时，网站限制了请求频率（HTTP 429），因此该网址未经确认。",
     "檢查該網址時，網站限制了請求頻率（HTTP 429），因此該網址未經確認。"),
    (r"This site answers the automated address check with HTTP 404 for every page, so the "
     r"address was not confirmed\.",
     "该网站对自动网址检查一律返回 HTTP 404，因此该网址未经确认。",
     "該網站對自動網址檢查一律回覆 HTTP 404，因此該網址未經確認。"),
    # The full stop closing a part that ends without one, such as "(... verified)."
    (r"\.", "。", "。"),
)
_COMPILED_ZH = tuple((re.compile(english + r"\s*"), simplified) for english, simplified, _ in _PARTS)
_COMPILED_TW = tuple((re.compile(english + r"\s*"), traditional) for english, _, traditional in _PARTS)


def note_in_chinese(note: str, language: str = "Simplified Chinese") -> str | None:
    """The note in Simplified or Traditional Chinese, or None when any part is not in the table."""
    compiled = _COMPILED_TW if language == "Traditional Chinese" else _COMPILED_ZH
    note = note.strip()
    parts: list[str] = []
    at = 0
    while at < len(note):
        for pattern, chinese in compiled:
            match = pattern.match(note, at)
            if match:
                parts.append(chinese.format(**match.groupdict()))
                at = match.end()
                break
        else:
            return None
    return "".join(parts).replace("。；", "；")
