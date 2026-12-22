"""Garante o Chromium da versão instalada do Playwright: o update.sh das versões até a 1.4 troca a biblioteca
sem trocar o navegador, e os testes de render falhariam na primeira atualização."""
import subprocess
import sys

subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], stdout=subprocess.DEVNULL, check=False)
