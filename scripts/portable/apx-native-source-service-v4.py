#!/usr/bin/env python3
"""Future Host service for GUI-only Windows media preparation."""
from pathlib import Path
import sys
sys.path.insert(0,'/usr/lib/apx')
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'src'))
import apx_host_services_peer as peer
from apx_portable_native_source import serve
if __name__=='__main__':serve(peer)
