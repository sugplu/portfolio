# EDITportie

On the Mac with the shared Résumé folder mounted, double-click `EDITportie.command` in Finder. The editor opens at http://127.0.0.1:8613/.

**Save & sync files** updates the portfolio, private PDF, Word and Markdown résumé, and phone-free public PDF in the shared folder. Changing the name updates both documents. The public preview and the résumé link to portfolio.dominares.org.

**Publish to GitHub & live site** uses your existing GitHub sign-in to publish the portfolio HTML and the public PDF. It checks the live files after upload. The private résumé files stay in the parent Résumé folder.

The editor needs Python 3.12 or newer, `uv`, Git, and the existing `build_resume.py` in the parent of the Portfolio folder. GitHub holds this editor’s source. The editing server only runs on the local Mac.
