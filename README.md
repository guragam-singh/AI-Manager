AI-Manager
=========

A platform / Project i made for hack Club Crossroads that takes a project idea, splits it into tasks,and divides the work between your AI coding CLIs in separate git worktrees, checks the code before merging, and then installs dependencies and opens the finished app in your browser.

I couldn't Deploy it anywhere because it runs locally on your laptop and it needs CLIs downloaded on your laptop to run and it manages git worktrees
so i made a demo video to show you how it works and how you can test it too

Demo Video -  https://youtu.be/E-xtf_diro4

What you need:
- Python 3.11+
- Git
- Node.js and npm (if the app you're building has a JS frontend)
- At least one coding CLI (codex, agent, or agy) or an API key (Gemini, Groq, Openrouter, Cerebras)

Setup & Run :
git clone https://github.com/guragam-singh/AI-Manager.git

cd AI-Manager

python -m venv .venv

.\.venv\Scripts\pip.exe install -e .

.\.venv\Scripts\ai-manager.exe ui --open

How to use it:
1. Open Setup & Agents and click Run Auto-Setup to scan your CLIs and models.
2. Pick the model you want for each CLI from the dropdown (or type one in).
3. Click + New Run, write what you want to build, and generate the plan.
4. Approve the plan and hit Execute.
5. When it finishes, it installs the app's packages, starts the servers, and opens the site in your browser.
