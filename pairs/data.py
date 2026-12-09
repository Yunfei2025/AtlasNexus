# -*- coding: utf-8 -*-
"""
Data Cache Module for Pair Analysis

This module handles data caching and loading functionality.
"""
import os
import pathlib
from functools import lru_cache
from typing import Optional
import pandas as pd

from settings.paths import DIR_INPUT


class DataCache:
    """Singleton class for managing data cache"""
    _instance = None
    _cache = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @lru_cache(maxsize=32)
    def get_cached_data(self, btype: str) -> Optional[pd.DataFrame]:
        """Cache data loading to avoid repeated file I/O operations"""
        # Get path relative to the generators folder
        current_path = pathlib.Path(__file__).parent.parent.parent
        file_path = os.path.join(current_path, 'input', f'{btype}-cvpx.pkl')
        
        if file_path in self._cache:
            print(f"Using cached data for {btype}")
            return self._cache[file_path]
        
        try:
            if not os.path.exists(file_path):
                print(f"File not found: {file_path}")
                return None
                
            data = pd.read_pickle(file_path)
             
            if 'ytm_act' in data:
                ytm_data = data['ytm_act']
                self._cache[file_path] = ytm_data
                return ytm_data
            else:
                self._cache[file_path] = data
                return data
                
        except Exception as e:
            print(f"❌ Error loading {btype} data: {e}")
            print(f"   File path: {file_path}")
            return None

    def clear_cache(self) -> None:
        """Clear the data cache"""
        self._cache.clear()
        self.get_cached_data.cache_clear()

    def cache_size(self) -> int:
        """Get current cache size"""
        return len(self._cache)


def get_realtime_mid_ytm(instrument: str, inst_type: str) -> Optional[float]:
    """Return the latest bid/ofr mid-quote YTM for a single bond or IRS leg.

    Bond legs (TBond/CBond) read Bid/Ofr from ``{btype}-rtquo.pkl``.
    IRS legs read QtPx (falling back to Bid/Ofr mid) from ``IRS-spdsrt.pkl``.
    Returns None if no realtime quote is currently available.
    """
    try:
        if inst_type == 'IRS':
            # Raw Wind quote first (IRS-spdsrt.pkl is only as fresh as the last full refresh).
            try:
                wrt = pd.read_pickle(str(DIR_INPUT / 'windrt.pkl')).get('IRS')
                if isinstance(wrt, pd.DataFrame) and instrument in wrt.index:
                    r = wrt.loc[instrument]
                    w_bid = pd.to_numeric(r.get('买价收益率'), errors='coerce')
                    w_ofr = pd.to_numeric(r.get('卖价收益率'), errors='coerce')
                    if pd.notna(w_bid) and pd.notna(w_ofr):
                        return float((w_bid + w_ofr) / 2)
                    w_last = pd.to_numeric(r.get('成交收益率'), errors='coerce')
                    if pd.notna(w_last):
                        return float(w_last)
            except Exception:
                pass
            data = pd.read_pickle(str(DIR_INPUT / 'IRS-spdsrt.pkl'))
            if not isinstance(data, dict):
                return None
            df = data.get('spreads')
            if not isinstance(df, pd.DataFrame) or instrument not in df.index:
                return None
            row = df.loc[instrument]
            qt_px = pd.to_numeric(row.get('QtPx'), errors='coerce')
            if pd.notna(qt_px):
                return float(qt_px)
            bid = pd.to_numeric(row.get('Bid'), errors='coerce')
            ofr = pd.to_numeric(row.get('Ofr'), errors='coerce')
            if pd.notna(bid) and pd.notna(ofr):
                return float((bid + ofr) / 2)
            return None

        if inst_type in ('TBond', 'CBond'):
            # Raw Wind bid/ofr YTM first: {btype}-rtquo.pkl only prices bonds inside the curve
            # universe (1-10Y), so 20Y/30Y on-the-runs (2600005/2600006) are never in it, and the
            # file is only as fresh as the last curve refresh. windrt.pkl covers every bond.
            try:
                wrt = pd.read_pickle(str(DIR_INPUT / 'windrt.pkl')).get(inst_type)
                if isinstance(wrt, pd.DataFrame) and instrument in wrt.index:
                    w_bid = pd.to_numeric(wrt.loc[instrument].get('买价收益率'), errors='coerce')
                    w_ofr = pd.to_numeric(wrt.loc[instrument].get('卖价收益率'), errors='coerce')
                    if pd.notna(w_bid) and pd.notna(w_ofr):
                        return float((w_bid + w_ofr) / 2)
            except Exception:
                pass
            pxrt = pd.read_pickle(str(DIR_INPUT / f'{inst_type}-rtquo.pkl'))
            if not isinstance(pxrt, dict):
                return None
            quote = pxrt.get('Quote')
            if not isinstance(quote, pd.DataFrame):
                return None
            if 'ID' in quote.columns:
                quote = quote.set_index('ID')
            if instrument not in quote.index:
                return None
            row = quote.loc[instrument]
            bid = pd.to_numeric(row.get('Bid'), errors='coerce')
            ofr = pd.to_numeric(row.get('Ofr'), errors='coerce')
            if pd.notna(bid) and pd.notna(ofr):
                return float((bid + ofr) / 2)
            return None

        return None
    except Exception:
        return None