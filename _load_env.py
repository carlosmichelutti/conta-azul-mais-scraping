import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / '.env')

conta_azul_mais_user = os.getenv('CONTA_AZUL_MAIS_USER')
conta_azul_mais_pass = os.getenv('CONTA_AZUL_MAIS_PASS')
