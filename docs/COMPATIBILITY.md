# Compatibility matrix

"Tested" below means automated tests on synthetic pages in the cloud session of 2026-12-22. **No row has been run against the live site yet.** The live columns are for the first acceptance run on the laptop.

| Site or flow | What the code does | Tested | Live status |
| --- | --- | --- | --- |
| Naukri search | Builds `naukri.com/<query>-jobs-in-<city>`; job links are URLs containing `/job-listings-`; id = trailing number | Synthetic snapshot | Not run. Listing markup and URL format assumed from public URLs |
| Naukri job page | Generic posting extraction (h1, main text, Apply button) + Qwen analysis | Synthetic | Not run |
| Naukri apply | Generic form engine; login/OTP handed to you | Synthetic | Not run. Many Naukri applies are one-click after sign-in, so there may be no form |
| Indeed search | `in.indeed.com/jobs?q=&l=`; job links carry `jk=`; id = `jk` | Synthetic | Not run. Indeed often shows human checks to automated browsers: expect handoffs |
| Indeed apply | Generic form engine | Synthetic | Not run |
| Google Jobs | No adapter. Open the results yourself and use "The page open in the agent browser" | – | Unsupported as a search source |
| Instahyre | No adapter; generic extraction on any page you open | – | Unknown |
| Company career page (single job URL) | Generic posting extraction, stored as one job | Synthetic + API test | Not run |
| ATS: Greenhouse, Lever, Workday, SmartRecruiters, Ashby, Workable, iCIMS, SuccessFactors, Taleo, Zoho Recruit, Keka, Darwinbox, Freshteam | Recognized host (source = `ats`, suggested in Domains); forms go through the generic engine | – | Not run. Workday multi-page flows and account creation are expected to need you |
| Sign-in, OTP, CAPTCHA, human checks | Detected and handed to you; never automated | Unit tests | – |
| Multi-page forms | Each page is filled after you or the agent moves to it; "Next" clicks are not automated except through a learned, validated skill | Partial | – |
| Custom dropdowns (non-native) | Not filled by rules; handoff + learned skill | Partial | – |
| File upload | Native `<input type=file>` via MCP file chooser, verified from the harness inventory | Synthetic | Not run |
