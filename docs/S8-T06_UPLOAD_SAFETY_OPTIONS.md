# S8-T06 / M3: making client file uploads safe (OPTIONS, 2026-12-27)

Status: **Owner chose A on 2026-12-27: uploads stay off. The switch is built (`NEXORO_UPLOADS`, off unless `on`); B is built when a client needs files.** Covers FILE-C7 (`docs/SECURITY_PLAN.md`), required before real client files are accepted (RG1).

## What is true today
| Way in | State on staging | What is accepted | Where it goes |
|---|---|---|---|
| **Files in a chat** | **Off, as far as the setup files show.** It needs `NEXORO_FILE_STORAGE_DIR`, which `render.yaml` and the setup guide never set; without it the server answers "unavailable". Not checked in Render itself | PDF and plain text, 10 MB, 5 per message | A folder on one server |
| **Knowledge documents** | **On until the switch is live, but no screen uses it.** A signed-in owner or member could send one with a direct call | Text, Markdown, CSV, JSON, HTML, Word; 5 MB | The database |
| Email attachments | No code found that stores them | - | - |

**Chat files cannot simply be switched on.** The API saves the file and the worker reads it, but on Render two services cannot share a disk. Hosted uploads
need shared storage first, such as Supabase Storage. PDF reports that agents make use the same storage, so they are off on staging too.

**Already safe:** the name, the declared type and the first bytes must agree; downloads are never opened inside the page; nothing in a file is run; each client reaches
only its own files.
**Not safe yet:** nothing looks for viruses, and files are read inside the same process that holds Nexoro's keys, so a flaw in the PDF reader would matter.

## The options
| | A. Keep uploads off for now | B. Scan every file | C. Text only, no file handed back |
|---|---|---|---|
| What the client gets | Chat, tasks and email, without files | Uploads and PDF reports | Agents read the document's text; nobody can download the original |
| Virus risk | None from files | Low: known viruses are stopped, brand-new ones may not be | Low for people; the PDF reader still opens unknown files |
| Work | Small: close the Knowledge way in, hide the attach button | Large: shared storage, a scanning step, tests | Medium: shared storage or direct reading, new rules |
| Monthly cost | $0 | About $20 to $85 (next table) | $0 to small |
| Meets the security plan? | Yes, it asks for scanning only when uploads are on | Yes | **No:** needs a written exception |

## If B: who scans?
| | Cost per month | Good | Bad |
|---|---|---|---|
| **ClamAV on our own server** | about **$85** on Render (needs 4 GB; 3 GB is the stated minimum) | Files never leave our services; free software | Most expensive to run; we keep it updated and running |
| **Cloudmersive** | about **$20** for 10,000 scans. The free plan is for evaluation, 600 scans, 3.5 MB per file | Cheapest; says it keeps no copy | Client files go to another company, which must be named to clients |
| **attachmentAV** | **€49** for 50,000 scans | Offers an India region | Same; how long it keeps files was not found |
| VirusTotal | - | - | **Ruled out:** the free service bans commercial use and may share files with others |

Supabase Storage: 1 GB included in the free plan, 100 GB in Pro. No built-in virus scanning was found in its pages.

**How B would work:** upload → stored but locked → scanned → only a clean file can be read by an agent or downloaded. If the scanner does not answer, the file **stays
locked**; it is never let through. An infected file is deleted and the client is told. Tested with the standard harmless test file (EICAR).

## Recommendation
**A now, B when the first client really needs files.** It costs nothing, removes the risk, and stops M3 from blocking the first client.
B is then built once, with real needs known. C saves little work and needs an exception.

A means:
1. One server switch for uploads, **off unless set**, that covers chat files and Knowledge documents. The server refuses, not only the screen.
2. The attach button is hidden while it is off.
3. A test that every way in is refused while it is off.

## Decisions for the owner
- **D1.** A, B or C? Recommended: A now, B later.
- **D2.** Must the first client be able to send files or get PDF reports? If yes, choose B now.
- **D3.** (Only for B) May client files go to an outside scanning company? If no: ClamAV. If yes: compare Cloudmersive and attachmentAV on data terms first.

## Sources (read 2026-12-27; prices can change)
[ClamAV memory](https://docs.clamav.net/manual/Installing/Docker.html), [Render prices](https://render.com/pricing), [Render disks](https://render.com/docs/disks),
[Cloudmersive](https://cloudmersive.com/pricing-small-business), [attachmentAV](https://www.attachmentav.com/pricing/virus-malware-scan-api/),
[Supabase prices](https://supabase.com/pricing), [VirusTotal rules](https://docs.virustotal.com/docs/public-vs-premium-api) (search summary only).
