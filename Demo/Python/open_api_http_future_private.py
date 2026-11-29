import json
from typing import Dict, Optional, Any, List
import requests
import os
import importlib

if os.path.exists('../open-api/Demo/Python/config.py'):
    spec = importlib.util.spec_from_file_location(
        "custom_helpers",
        "../open-api/Demo/Python/config.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    Config = module.Config
else:
    spec = importlib.util.spec_from_file_location(
        "custom_helpers",
        "./config.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    Config = module.Config

from error_codes import ErrorCode
from open_api_http_sign import get_auth_headers, sort_params
import logging
import asyncio
import time

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s')



class RateLimiter:
    """Simple minimum-interval rate limiter for API calls."""

    def __init__(self, min_interval: float = 0.25):
        self.min_interval = min_interval
        self._last_call = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call = time.monotonic()


def _call_with_retry(
    rate_limiter: RateLimiter,
    func,
    *args,
    max_retries: int = 3,
    base_backoff: float = 1.0,
    **kwargs,
):
    for attempt in range(max_retries + 1):
        rate_limiter.wait()
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            msg = str(exc).lower()
            is_rate_limit = "429" in msg or "rate limit" in msg or "too many requests" in msg
            if not is_rate_limit or attempt == max_retries:
                raise
            time.sleep(base_backoff * (2 ** attempt))


def _opposite_side(side: str) -> str:
    normalized = side.upper()
    if normalized == "BUY":
        return "SELL"
    if normalized == "SELL":
        return "BUY"
    raise ValueError(f"Unsupported order side: {side!r}")


class OpenApiHttpFuturePrivate:
    def __init__(self, config: Config):
        """
        Initialize OpenApiHttpFuturePrivate class
        
        Args:
            config: Configuration object containing api_key and secret_key
        """
        self.config = config
        self.api_key = config.api_key
        self.secret_key = config.secret_key
        self.base_url = config.uri_prefix
        self.session = requests.Session()
        
        # Set common request headers
        self.session.headers.update({
            "language": "en-US",
            "Content-Type": "application/json"
        })
        
    def _handle_response(self, response: requests.Response) -> Dict[str, Any]:
        """
        Handle response
        
        Args:
            response: Response object
            
        Returns:
            Dict[str, Any]: Response data
            
        Raises:
            Exception: When response status code is not 200 or business status code is not 0
        """
        if response.status_code != 200:
            raise Exception(f"HTTP Error: {response.status_code}")
        
        data = response.json()
        if data["code"] != 0:
            error = ErrorCode.get_by_code(data["code"])
            if error:
                raise Exception(str(error))
            raise Exception(f"Unknown Error: {data['code']} - {data['msg']}")
        
        return data["data"]
    
    def get_account(self, margin_coin: str = "USDT") -> Dict[str, Any]:
        """
        Get account information
        
        Args:
            margin_coin: Margin currency, default USDT
            
        Returns:
            Dict[str, Any]: Account information
        """
        url = f"{self.base_url}/api/v1/futures/account"
        params = {
            "marginCoin": margin_coin
        }
        
        query_string = sort_params(params)
        headers = get_auth_headers(self.api_key, self.secret_key, query_string)
        
        response = self.session.get(url, params=params, headers=headers)
        return self._handle_response(response)
    def change_leverage(self, symbol, leverage = 20, marginCoin = 'USDT'):
        url = f"{self.base_url}/api/v1/futures/account/change_leverage"
        data = {
          "symbol": symbol,
          "leverage": leverage,
          "marginCoin": marginCoin
        }
        body = json.dumps(data)
        headers = get_auth_headers(self.api_key, self.secret_key, body=body)
        
        response = self.session.post(url, json=data, headers=headers)
        return self._handle_response(response)
    def get_symbol_info(self, symbol: str = ""):
        url = "https://fapi.bitunix.com/api/v1/futures/market/trading_pairs"
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()
        if not symbol:
            return data.get("data", [])
        for item in data.get("data", []):
            if item["symbol"] == symbol:
                return item
        raise ValueError(f"Symbol {symbol} not found")

    def precision_from_ticksize(self, tick_size: str) -> int:
        # e.g. tick_size = "0.0001"
        if '.' not in tick_size:
            return 0
        decimals = tick_size.rstrip('0').split('.')[-1]
        return len(decimals)
    def get_price_precision(self, symbol):
        return self.precision_from_ticksize(self.get_symbol_info(symbol)['tickSize'])
    def get_symbol_detail(self):
        url = "https://fapi.bitunix.com/api/v1/futures/market/trading_pairs"
        response = requests.get(url)
        response.raise_for_status()
        return response.json().get("data", [])
    def get_precision(self, symbol: str):
        data = self.get_symbol_info()
        for item in data:
            if item["symbol"] == symbol:
                return int(item["basePrecision"]), int(item["quotePrecision"])

        raise ValueError(f"Symbol {symbol} not found")
    def adjust_to_precision(self, value: float, precision: int) -> float:
        """
        Rounds the value down to the allowed precision.
        
        Args:
            value (float): The value to adjust (quantity or price).
            precision (int): Number of decimal places allowed.

        Returns:
            float: Value rounded down (truncated) to the given precision.
        """
        factor = 10 ** precision
        return int(value * factor) / factor
    def place_order(self, symbol: str, side: str, order_type: str, qty: str, 
                   price: Optional[str] = None, position_id: Optional[str] = None,
                   trade_side: str = "OPEN", effect: str = "GTC", reduce_only: bool = False,
                   client_id: Optional[str] = None, tp_price: Optional[str] = None,
                   tp_stop_type: Optional[str] = None, tp_order_type: Optional[str] = None,
                   tp_order_price: Optional[str] = None, sl_price: Optional[str] = None,
                   sl_stop_type: Optional[str] = None, sl_order_type: Optional[str] = None,
                   sl_order_price: Optional[str] = None) -> Dict[str, Any]:
        """
        Place order
        
        Args:
            symbol: Trading pair
            side: Direction, BUY or SELL
            order_type: Order type, LIMIT or MARKET
            qty: Quantity
            price: Price, required when order_type is LIMIT
            position_id: Position ID
            trade_side: Trading direction, OPEN (open position) or CLOSE (close position), default OPEN
            effect: Order validity period, default GTC
            reduce_only: Whether to reduce position only
            client_id: Client order ID
            tp_price: Take profit price
            tp_stop_type: Take profit trigger type, MARK (mark price) or LAST (last price)
            tp_order_type: Take profit order type, LIMIT or MARKET
            tp_order_price: Take profit order price
            
        Returns:
            Dict[str, Any]: Order information
        """
        quantityPrecision, pricePrecision = self.get_precision(symbol)
        qty = self.adjust_to_precision(float(qty), quantityPrecision)
        if tp_price:
            tp_price = (self.adjust_to_precision(float(tp_price), pricePrecision) if pricePrecision > 0 else tp_price) if tp_price else tp_price
        if sl_price:
            sl_price = self.adjust_to_precision(float(sl_price), pricePrecision) if pricePrecision > 0 else sl_price
        url = f"{self.base_url}/api/v1/futures/trade/place_order"
        data = {
            "symbol": symbol,
            "side": side,
            "orderType": order_type,
            "qty": qty,
            "tradeSide": trade_side,
            "effect": effect,
            "reduceOnly": reduce_only
        }
        
        if price is not None:
            data["price"] = price
        if position_id is not None:
            data["positionId"] = position_id
        if client_id is not None:
            data["clientId"] = client_id
        if tp_price is not None:
            data["tpPrice"] = tp_price
        if tp_stop_type is not None:
            data["tpStopType"] = tp_stop_type
        if tp_order_type is not None:
            data["tpOrderType"] = tp_order_type
        if tp_order_price is not None:
            data["tpOrderPrice"] = tp_order_price
        if sl_price is not None:
            data["slPrice"] = sl_price
        if sl_stop_type is not None:
            data["slStopType"] = sl_stop_type
        if sl_order_type is not None:
            data["slOrderType"] = sl_order_type
        if sl_order_price is not None:
            data["slOrderPrice"] = sl_order_price

            
        body = json.dumps(data)
        headers = get_auth_headers(self.api_key, self.secret_key, body=body)
        
        response = self.session.post(url, json=data, headers=headers)
        return self._handle_response(response)
    def close_opposite_directions(self, symbol, target_side):
        if not hasattr(self, "_rate_limiter"):
            self._rate_limiter = RateLimiter(min_interval=0.25)
        positions: List[Dict[str, Any]] = _call_with_retry(
            self._rate_limiter,
            self.get_pending_positions,
            symbol=symbol,
        )
        
        opposite_side = _opposite_side(target_side)
        close_results: List[Dict[str, Any]] = []
        print(positions)
        for pos in positions:
            pos_symbol = pos.get("symbol", symbol)
            raw_pos_side = str(
                pos.get("side")
                or pos.get("positionSide")
                or pos.get("posSide")
                or pos.get("direction")
                or ""
            ).upper()
            pos_qty = float(pos.get("qty") or pos.get("size") or pos.get("positionAmt") or 0)

            if pos_symbol != symbol or abs(pos_qty) == 0:
                continue

            if raw_pos_side == "LONG":
                raw_pos_side = "BUY"
            elif raw_pos_side == "SHORT":
                raw_pos_side = "SELL"

            if raw_pos_side == opposite_side:
                close_resp = _call_with_retry(
                    self._rate_limiter,
                    self.place_order,
                    symbol=symbol,
                    side=target_side,
                    order_type="MARKET",
                    qty=str(abs(pos_qty)),
                    position_id=pos.get("positionId") or pos.get("position_id"),
                    trade_side="CLOSE",
                    effect="IOC",
                    reduce_only=True,
                )
                close_results.append(close_resp)
        return close_results
    def close_opposite_and_place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        qty: str,
        price: Optional[str] = None,
        position_id: Optional[str] = None,
        trade_side: str = "OPEN",
        effect: str = "GTC",
        reduce_only: bool = False,
        client_id: Optional[str] = None,
        tp_price: Optional[str] = None,
        tp_stop_type: Optional[str] = None,
        tp_order_type: Optional[str] = None,
        tp_order_price: Optional[str] = None,
        sl_price: Optional[str] = None,
        sl_stop_type: Optional[str] = None,
        sl_order_type: Optional[str] = None,
        sl_order_price: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Close any open positions for `symbol` on the opposite side of `side`,
        then place the new order using `self.place_order` under rate limiting.
        """
        if not hasattr(self, "_rate_limiter"):
            self._rate_limiter = RateLimiter(min_interval=0.25)

        target_side = side.upper()
        close_results = self.close_opposite_directions(symbol, target_side)

        # Replace `self.get_positions` with your class's actual position-fetching method
        

        new_order_resp = _call_with_retry(
            self._rate_limiter,
            self.place_order,
            symbol=symbol,
            side=target_side,
            order_type=order_type,
            qty=qty,
            price=price,
            position_id=position_id,
            trade_side=trade_side,
            effect=effect,
            reduce_only=reduce_only,
            client_id=client_id,
            tp_price=tp_price,
            tp_stop_type=tp_stop_type,
            tp_order_type=tp_order_type,
            tp_order_price=tp_order_price,
            sl_price=sl_price,
            sl_stop_type=sl_stop_type,
            sl_order_type=sl_order_type,
            sl_order_price=sl_order_price,
        )

        return {
            "closed_positions": close_results,
            "order": new_order_resp,
        }
    def cancel_orders(self, symbol: str, order_list: List[Dict[str, str]]) -> Dict[str, Any]:
        """
        Cancel multiple orders
        
        Args:
            symbol: Trading pair
            order_list: List of orders, each containing orderId or clientId
            
        Returns:
            Dict[str, Any]: Cancellation result
        """
        url = f"{self.base_url}/api/v1/futures/trade/cancel_orders"
        
        data = {
            "symbol": symbol,
            "orderList": order_list
        }
            
        body = json.dumps(data)
        headers = get_auth_headers(self.api_key, self.secret_key, body=body)
        
        response = self.session.post(url, json=data, headers=headers)
        return self._handle_response(response)
    
    def get_history_orders(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        """
        Get historical orders
        
        Args:
            symbol: Trading pair, if not provided, get orders for all trading pairs
            
        Returns:
            Dict[str, Any]: Historical order list
        """
        url = f"{self.base_url}/api/v1/futures/trade/get_history_orders"
        params = {}
        if symbol:
            params["symbol"] = symbol
            
        query_string = sort_params(params)
        headers = get_auth_headers(self.api_key, self.secret_key, query_string)
        
        response = self.session.get(url, params=params, headers=headers)
        return self._handle_response(response)

    def get_history_positions(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        """
        Get historical position information
        
        Args:
            symbol: Trading pair, if not provided, get all positions
            
        Returns:
            Dict[str, Any]: Historical position information
        """
        url = f"{self.base_url}/api/v1/futures/position/get_history_positions"
        params = {}
        if symbol:
            params["symbol"] = symbol
            
        query_string = sort_params(params)
        headers = get_auth_headers(self.api_key, self.secret_key, query_string)
        
        response = self.session.get(url, params=params, headers=headers)
        return self._handle_response(response)
    def get_pending_positions(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        """
        Get historical position information
        
        Args:
            symbol: Trading pair, if not provided, get all positions
            
        Returns:
            Dict[str, Any]: Historical position information
        """
        url = f"{self.base_url}/api/v1/futures/position/get_pending_positions"
        params = {}
        if symbol:
            params["symbol"] = symbol
            
        query_string = sort_params(params)
        headers = get_auth_headers(self.api_key, self.secret_key, query_string)
        
        response = self.session.get(url, params=params, headers=headers)
        return self._handle_response(response)
    def has_prending_positions(self, symbol):
        return any(self.get_pending_positions(symbol))
    def get_current_price(self, symbol):
        url = "https://fapi.bitunix.com/api/v1/futures/market/funding_rate"
        params = {}
        if symbol:
            params["symbol"] = symbol
            
        query_string = sort_params(params)
        headers = get_auth_headers(self.api_key, self.secret_key, query_string)
        response = self.session.get(url, params=params, headers=headers)
        return float(self._handle_response(response).get("markPrice", -1))
async def main():
    """Main function example"""
    # Load configuration
    config = Config()
    
    # Create client
    client = OpenApiHttpFuturePrivate(config)
    
    try:
        # Get account information
        account = client.get_account()
        logging.info(f"Account info: {account}")
        logging.info(f"Account info: {client.get_current_price('BTCUSDT')}")
        """
        WARNING!!! This is example code for placing and canceling orders. If you are using a real account,
        please be cautious when uncommenting for testing, as any financial losses will be your responsibility.
        """
        # # Example order placement (limit order)
        # order = client.place_order(
        #     symbol="BTCUSDT",
        #     side="BUY",
        #     order_type="LIMIT",
        #     qty="0.5",
        #     price="60000",
        #     trade_side="OPEN",
        #     effect="GTC",
        #     reduce_only=False,
        #     client_id=time.strftime("%Y%m%d%H%M%S", time.localtime()),
        #     tp_price="61000",
        #     tp_stop_type="MARK",
        #     tp_order_type="LIMIT",
        #     tp_order_price="61000.1"
        # )
        # logging.info(f"Place order result: {order}")
        #
        # # Example order cancellation
        # if order and "orderId" in order:
        #     cancel_result = client.cancel_orders("BTCUSDT", [
        #         {"orderId": order["orderId"]},
        #         {"clientId": order["clientId"]}
        #     ])
        #     logging.info(f"Cancel orders result: {cancel_result}")
        
    except Exception as e:
        logging.error(f"Error in main: {e}")

if __name__ == "__main__":
    asyncio.run(main()) 
