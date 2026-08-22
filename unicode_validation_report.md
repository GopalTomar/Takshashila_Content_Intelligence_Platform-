# Unicode Validation Report

Every URL below appears in the production crawl log with a `UnicodeEncodeError` (latin-1
cannot encode `\u2019`/`\u2013`). After the fix each is encoded to an ASCII, latin-1-safe
form that `requests` can transmit. Verified programmatically.

| # | Original (excerpt) | latin-1 safe after fix | ASCII |
|---|---|---|---|
| 1 | …/a-pathway-to-ai-governance.pdf | yes | yes |
| 2 | …/srikrishna-upadhyaya.html | yes | yes |
| 3 | …/Examining-the-Opportunities-and-Challenges-for | yes | yes |
| 4 | …/20220606-How-States -Negotiated-in-the-UN’s-OE | yes | yes |
| 5 | …/A-Background-to-India’s-Position-in-the-Advanc | yes | yes |
| 6 | …/Economic-Implications-of-WhatsApp’s-Lawsuit-ag | yes | yes |
| 7 | …/The-case-of-the-farmers’-protests-in-India.pdf | yes | yes |
| 8 | …/TDD-Human-Capital-Investment-Model-for-India’s | yes | yes |
| 9 | …/Risks-to-India’s-national-security-from-tensio | yes | yes |
| 10 | …/20141029-Reforming-ONGC-Videsh-for-India's-Ene | yes | yes |

**Result: 10/10 URLs now transmit safely. All ASCII: True.**

Referrer headers are encoded identically, which is why plainly-ASCII targets such as
`a-pathway-to-ai-governance.pdf` (which failed only because their *linking* page's URL
carried a smart quote) now succeed.
