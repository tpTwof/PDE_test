"""Keep local test runs independent of deployment secrets and cloud access."""

import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["KB_CLOUD"] = "0"
