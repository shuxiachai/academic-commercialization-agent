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

# (English part, Chinese part). Numbers, names, DOIs and hosts are kept as
# captured. "citations?" matches the "1 citations" saved before #949 as well
# as the "1 citation" written since.
_PARTS: tuple[tuple[str, str], ...] = (
    # Crossref
    (r"DOI, title, and topic matched; evidence summary uses Crossref abstract\.",
     "DOI、标题和主题均匹配；证据摘要取自 Crossref 摘要。"),
    (r"DOI, title, and topic matched; evidence summary uses DOI-consistent search snippet\.",
     "DOI、标题和主题均匹配；证据摘要取自与 DOI 一致的搜索摘要。"),
    (r"0 citations (?P<years>\d+) years? after publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {years} 年后" + _ZERO_CITATIONS_ZH),
    (r"0 citations (?P<days>\d+) days? after publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {days} 天后" + _ZERO_CITATIONS_ZH),
    (r"0 citations after (?P<days>\d+)d since publication — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表 {days} 天后" + _ZERO_CITATIONS_ZH),
    (r"0 citations after publication date unknown — treat findings conservatively; "
     r"independent corroboration recommended\.",
     "发表日期不详，" + _ZERO_CITATIONS_ZH),
    (r"Publisher '(?P<publisher>.+?)' appears on predatory/low-quality journal lists\. "
     r"Findings should not be cited without independent corroboration\.",
     "出版方“{publisher}”被列入掠夺性/低质量期刊名单。未经独立佐证不应引用其结论。"),
    (r"Publisher '(?P<publisher>.+?)' operates legitimate journals but is flagged for "
     r"volume/speed issues; verify the specific journal's impact factor\.",
     "出版方“{publisher}”经营正规期刊，但因发文量/速度问题被标记；请核实具体期刊的影响因子。"),
    # OpenAlex and Semantic Scholar
    (r"(?P<index>OpenAlex|Semantic Scholar) record: DOI resolves; journal record "
     r"\(peer-review status not independently verified\)",
     "{index} 记录：DOI 可解析；期刊记录（同行评审状态未经独立核实）"),
    (r", (?P<count>[\d,]+) citations?\.", "，被引 {count} 次。"),
    (r"(?P<count>[\d,]+) citations? \((?P<index>OpenAlex|Semantic Scholar)\)\.", "{index} 统计被引 {count} 次。"),
    (r"Brief evidence summary — detailed findings may be limited\.", "证据摘要简短——详细结论可能有限。"),
    (r"Newly published \((?P<days>\d+) days? ago\); 0 citations is expected, not a quality signal\.",
     "新近发表（{days} 天前）；被引 0 次属正常，并非质量信号。"),
    (r"Newly published \((?P<days>\d+)d ago\); 0 citations is expected, not a quality signal\.",
     "新近发表（{days} 天前）；被引 0 次属正常，并非质量信号。"),
    # arXiv
    (r"arXiv preprint that also carries a DOI \((?P<doi>.+?)\), which usually means a journal version "
     r"exists — but the DOI alone does not establish that, and the text indexed here is the preprint\.",
     "带有 DOI（{doi}）的 arXiv 预印本，这通常意味着存在期刊版本——但仅凭 DOI 无法确认，且此处索引的是预印本文本。"),
    (r"arXiv preprint — not yet peer-reviewed; corroborate with published literature before citing "
     r"as definitive\.",
     "arXiv 预印本——尚未经同行评审；作为定论引用前，请以已发表文献佐证。"),
    (r"Brief abstract\.", "摘要简短。"),
    # PubMed
    (r"Indexed in PubMed \((?P<journal>.+?)\)\. Indexing covers editorials, letters and comments as "
     r"well as research articles, so it does not by itself establish that this record was peer reviewed\.",
     "已被 PubMed 收录（{journal}）。收录范围除研究论文外还包括社论、读者来信和评论，因此收录本身不能证明该记录经过同行评审。"),
    (r"Brief evidence summary\.", "证据摘要简短。"),
    # Preprints and repository deposits
    (r"General-purpose repository deposit \((?P<name>.+?)\): no editorial screening or peer review; "
     r"citations: (?P<count>[\d,]+)\. Do not rely on it for material conclusions without independent "
     r"corroboration\.",
     "通用存储库存档（{name}）：未经编辑筛选或同行评审；被引 {count} 次。未经独立佐证，请勿据此得出重要结论。"),
    (r"Preprint \((?P<name>.+?)\): not peer-reviewed; citations: (?P<count>[\d,]+)\. State findings as "
     r"provisional and corroborate with published work\.",
     "预印本（{name}）：未经同行评审；被引 {count} 次。请将结论表述为初步结论，并以已发表成果佐证。"),
    (r"Preprint copy \((?P<name>.+?)\) of a paper listed at (?P<publisher>.+?): "
     r"the linked copy is not the peer-reviewed version; citations: (?P<count>[\d,]+)\. "
     r"Check the published version before relying on it\.",
     "{name} 上的预印本，该论文另列于 {publisher}：所链接的版本不是经同行评审的版本；被引 {count} 次。"
     "依赖其结论前请核对正式发表的版本。"),
    (r"High-impact preprint: (?P<count>[\d,]+) citations \(backfilled via S2\)",
     "高影响力预印本：被引 {count} 次（经 S2 补全）"),
    (r"Upgraded after backfill: (?P<count>[\d,]+) citations?", "补全后升级：被引 {count} 次"),
    (r"; admitted by the earlier, looser title gate only to reach the academic minimum",
     "；仅为达到学术来源最低数量，由较早、较宽松的标题门槛收录"),
    # Patents
    (r"Lens\.org patent record: (?P<number>.+?); applicants: (?P<applicants>.+?); year: (?P<year>.+?)\. "
     r"Legal scope requires full claim review\.",
     "Lens.org 专利记录：{number}；申请人：{applicants}；年份：{year}。法律保护范围须经完整的权利要求审查。"),
    (r"Official WIPO or EPO patent database record", "WIPO 或 EPO 官方专利数据库记录"),
    (r"Secondary patent aggregator record; verify bibliographic and legal status against the issuing office",
     "二手专利聚合平台记录；请向授权机构核实著录信息和法律状态"),
    (r"; publication year: (?P<year>\d+)", "；公开年份：{year}"),
    (r"; legal scope still requires claim review\.", "；法律保护范围仍须经权利要求审查。"),
    (r"Applicant: as listed by Google Patents, which notes its list may be inaccurate; "
     r"not a legal title search\.",
     "申请人：依据 Google Patents 所列，该网站注明其列表可能不准确；并非法律权属检索。"),
    # Market and other web sources
    (r"Market-estimate release carried by (?P<host>\S+?); counted as a commercial market estimate, "
     r"not as reporting or a company disclosure\.",
     "由 {host} 刊载的市场估算发布稿；计为商业市场估算，而非新闻报道或公司披露。"),
    (r"Stale market data \(published (?P<year>\d+)\): commercial market estimates >3 years old have "
     r"low reliability\.",
     "市场数据陈旧（发布于 {year} 年）：超过 3 年的商业市场估算可靠性低。"),
    (r"Search-result title was structurally unusable \((?P<codes>[^)]*)\); the display label contains "
     r"only the identifier from the validated official URL\.",
     "搜索结果标题结构上不可用（{codes}）；显示标签仅包含经验证官方网址中的标识符。"),
    (r"Encyclopedia entry \(tertiary source\): useful for named operators and deployment history; "
     r"verify each claim against the primary sources it cites\.",
     "百科条目（三级来源）：可用于了解具名运营方和部署历史；请对照其引用的一手来源逐条核实。"),
    (r"Authoritative intergovernmental or independent research institution\.", "权威的政府间组织或独立研究机构。"),
    (r"Specialist nonprofit research or advocacy organization; verify primary claims\.",
     "专业非营利研究或倡导组织；请核实一手说法。"),
    (r"Independent policy research institution or think tank; verify primary data sources\.",
     "独立政策研究机构或智库；请核实一手数据来源。"),
    (r"Official medicines or medical-device regulator record\.", "药品或医疗器械监管机构的官方记录。"),
    (r"Official or WHO-recognised clinical-trial registry record\.", "官方或经 WHO 认可的临床试验注册库记录。"),
    (r"Official government source; authoritative within its stated scope\.", "官方政府来源；在其声明范围内具有权威性。"),
    (r"University or academic institution; credible for research outputs, verify for commercial claims\.",
     "大学或学术机构；其研究成果可信，商业说法需核实。"),
    (r"Official standards organization or standards registry\.", "官方标准组织或标准登记库。"),
    (r"Editorial source on the approved general-news list; verify primary claims\.",
     "列入核准综合新闻名单的编辑类来源；请核实一手说法。"),
    (r"Financial news host (?P<host>\S+?); content may be syndicated\. Hosting does not establish the "
     r"original release author or first-party company provenance\. Verify attribution and claims against "
     r"the original source\.",
     "财经新闻网站 {host}；内容可能为转载。刊载于该网站既不能确定原始发布者，也不能确定内容出自公司本身。请对照原始来源核实出处和说法。"),
    (r"Specialist trade publication; useful but not an independent primary record\.",
     "专业行业刊物；有参考价值，但不是独立的一手记录。"),
    (r"Commercial market estimate with potentially proprietary methodology\.", "商业市场估算，其方法可能为专有方法。"),
    (r"Major consulting or strategy firm; verify methodology and primary data\.",
     "大型咨询或战略公司；请核实其方法和一手数据。"),
    (r"Press release wire service; primary for attributed company announcements\.",
     "新闻稿发布平台；对署名的公司公告而言属一手来源。"),
    (r"Company-style content candidate inferred from URL shape; ownership and first-party attribution are "
     r"unverified\. Corroborate claims at the original source\.",
     "根据网址形态推断的公司类内容候选；所有权和第一方归属均未核实。请在原始来源处佐证相关说法。"),
    (r"Organisation site \(\.org\) admitted by its URL shape: not a company, and on none of the approved "
     r"lists\. Corroborate claims at the original source\.",
     "根据网址形态收录的机构网站（.org）：不是公司，也不在任何已核准名单上。请在原始来源处佐证相关说法。"),
    (r"News-style page inferred from URL shape; the site is on none of the approved news lists, and its "
     r"publisher and ownership are unverified\. Corroborate claims at the original source\.",
     "根据网址形态推断的新闻类页面；该网站不在已核准的新闻名单上，发布方和所有权均未核实。请在原始来源处佐证相关说法。"),
    (r"The site limited the rate of requests \(HTTP 429\) when the address was checked, so the "
     r"address was not confirmed\.",
     "检查该网址时，网站限制了请求频率（HTTP 429），因此该网址未经确认。"),
    (r"This site answers the automated address check with HTTP 404 for every page, so the "
     r"address was not confirmed\.",
     "该网站对自动网址检查一律返回 HTTP 404，因此该网址未经确认。"),
    # The full stop closing a part that ends without one, such as "(... verified)."
    (r"\.", "。"),
)
_COMPILED = tuple((re.compile(english + r"\s*"), chinese) for english, chinese in _PARTS)


def note_in_chinese(note: str) -> str | None:
    """The note in Chinese, or None when any part of it is not in the table."""
    note = note.strip()
    parts: list[str] = []
    at = 0
    while at < len(note):
        for pattern, chinese in _COMPILED:
            match = pattern.match(note, at)
            if match:
                parts.append(chinese.format(**match.groupdict()))
                at = match.end()
                break
        else:
            return None
    return "".join(parts).replace("。；", "；")
