#property strict

input long ExpectedAccountNumber = 0;
input int ExportEverySeconds = 60;
input datetime ExportFromServerTime = D'2026.11.30 00:00:00';
input int RollingLookbackDays = 0;
input datetime ExportBeforeServerTime = 0;

const string OutputName = "mt4-closed-trades.csv";
const int MaxRows = 10000;
const int MaxBytes = 1048576;

string CsvText(string value)
{
   StringReplace(value, "\"", "\"\"");
   return "\"" + value + "\"";
}

string WallTime(const datetime value)
{
   string formatted = TimeToString(value, TIME_DATE | TIME_SECONDS);
   StringReplace(formatted, ".", "-");
   return formatted;
}

bool WriteLine(const int file, const string line)
{
   uchar encoded[];
   // StringToCharArray count=-1 includes the terminating zero.
   const int length = StringToCharArray(line + "\r\n", encoded, 0, -1, CP_UTF8) - 1;
   if (length <= 0)
      return false;
   if (FileTell(file) + (ulong)length > (ulong)MaxBytes)
   {
      Print("MT4 closed trades export: selected history exceeds the snapshot byte limit.");
      return false;
   }
   return FileWriteArray(file, encoded, 0, length) == (uint)length;
}

bool WriteHistory(const int file)
{
   datetime cutoff = ExportFromServerTime;
   if (RollingLookbackDays > 0)
   {
      const datetime brokerNow = TimeCurrent();
      if (brokerNow < ExportFromServerTime)
         return false;
      const datetime rollingCutoff = (datetime)((long)brokerNow - (long)RollingLookbackDays * 86400);
      if (rollingCutoff > cutoff)
         cutoff = rollingCutoff;
   }
   if (!WriteLine(file, "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency"))
      return false;
   const int historyCount = OrdersHistoryTotal();
   const string currency = CsvText(AccountCurrency());
   int rows = 0;
   for (int position = 0; position < historyCount; position++)
   {
      if (!OrderSelect(position, SELECT_BY_POS, MODE_HISTORY))
         return false;
      const int type = OrderType();
      const datetime closedAt = OrderCloseTime();
      if ((type != OP_BUY && type != OP_SELL) || closedAt < cutoff
          || (ExportBeforeServerTime > 0 && closedAt >= ExportBeforeServerTime))
         continue;
      if (++rows > MaxRows)
      {
         Print("MT4 closed trades export: selected history exceeds the snapshot row limit.");
         return false;
      }
      const string side = type == OP_BUY ? "BUY" : "SELL";
      const string row = IntegerToString(OrderTicket()) + "," + CsvText(OrderSymbol()) + "," + side
         + "," + WallTime(OrderOpenTime()) + "," + WallTime(closedAt)
         + "," + DoubleToString(OrderProfit(), 8) + "," + DoubleToString(OrderCommission(), 8)
         + "," + DoubleToString(OrderSwap(), 8) + "," + currency;
      if (!WriteLine(file, row))
         return false;
   }
   return AccountInfoInteger(ACCOUNT_LOGIN) == ExpectedAccountNumber
      && OrdersHistoryTotal() == historyCount;
}

bool ExportHistory()
{
   if (AccountInfoInteger(ACCOUNT_LOGIN) != ExpectedAccountNumber)
      return false;
   const string staging = "mt4-closed-trades-" + IntegerToString(ChartID()) + ".tmp";
   const int file = FileOpen(staging, FILE_WRITE | FILE_BIN);
   if (file == INVALID_HANDLE)
      return false;

   bool complete = WriteHistory(file);
   if (complete)
   {
      ResetLastError();
      FileFlush(file);
      complete = GetLastError() == 0;
   }
   FileClose(file);
   if (complete && FileMove(staging, 0, OutputName, FILE_REWRITE))
      return true;
   FileDelete(staging);
   return false;
}

int OnInit()
{
   if (ExpectedAccountNumber <= 0 || AccountInfoInteger(ACCOUNT_LOGIN) != ExpectedAccountNumber
       || ExportEverySeconds < 30 || ExportEverySeconds > 3600 || ExportFromServerTime <= 0
       || RollingLookbackDays < 0 || RollingLookbackDays > 3650
       || (ExportBeforeServerTime != 0 && (ExportBeforeServerTime <= ExportFromServerTime || RollingLookbackDays > 0)))
   {
      Print("MT4 closed trades export: check local account, interval and history settings.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if (!EventSetTimer(ExportEverySeconds))
      return INIT_FAILED;
   OnTimer();
   return INIT_SUCCEEDED;
}

void OnTimer()
{
   if (!ExportHistory())
      Print("MT4 closed trades export: snapshot not published.");
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}
