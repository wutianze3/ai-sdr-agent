"""Launch in a dedicated Streamlit process with an isolated demo database."""
import os
from pathlib import Path
import runpy

os.environ['SDR_DEMO_ONLY']='1'
os.environ['PYTHON_DOTENV_DISABLED']='1'
runpy.run_path(str(Path(__file__).with_name('main.py')),run_name='__main__')
