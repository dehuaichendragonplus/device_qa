using System; using System.Collections.Generic; using AutoTest;
namespace FakeSdk {
  public class SaveDataBase { }
  public class Inventory : SaveDataBase { public int coins = 100; public List<int> items = new List<int>{1,2}; }
  public class Account : SaveDataBase { public string deviceId = "ABCDEFGH1234"; public string playerId = "p1"; }
  public class SaveManager {
    public static SaveManager Instance = new SaveManager();
    private Dictionary<string, int> other = new Dictionary<string, int>();
    private Dictionary<string, SaveDataBase> _saves = new Dictionary<string, SaveDataBase>{ ["Inventory"] = new Inventory(), ["Account"] = new Account() };
    public int dirty, saved;
    public void MarkDirty() { dirty++; } public void SaveNow() { saved++; }
  }
}
namespace FakeCore {
  public class SDK<T> { public static T Instance { get; set; } }
  public interface IStore { }
  public class Prof { public int v, disk; public void UpdateLocalVersion() { v++; } public void ForceSaveToDisk() { disk++; } }
  public class Ref<T> { public T Instance; }
  public class StoreBase { public Ref<Prof> Profile; }
  public class Gold : StoreBase { public int n = 1; }
  public class Store : IStore { private Dictionary<string, StoreBase> map = new Dictionary<string, StoreBase>(); public Store(Prof p) { map["Gold"] = new Gold { Profile = new Ref<Prof> { Instance = p } }; } }
}
class P {
  static int fails = 0;
  static void Check(string n, bool ok, object d = null) { Console.WriteLine((ok ? "通过 " : "失败 ") + n + (d != null ? "  " + d : "")); if (!ok) fails++; }
  static void Main() {
    typeof(Newtonsoft.Json.JsonConvert).ToString();   // 确保已加载（桥按名字在已加载程序集里找）
    var cfg = (Dictionary<string, object>)MiniJson.Parse(@"{""registries"":[
        {""flavor"":""missing"",""owner"":""NoSuch.Type.Instance"",""base_type"":""SaveDataBase""},
        {""flavor"":""fake"",""owner"":""FakeSdk.SaveManager.Instance"",""base_type"":""SaveDataBase"",""save"":[""$owner.MarkDirty()"",""$owner.SaveNow()""]}],
      ""redact"":[""Account""],""save_note"":""测试提示""}");
    var r = StorageAccess.Locate(cfg, out var why);
    Check("按配置找到注册表（跳过不存在的第一项，按值类型定位不被别的字典干扰）", r != null && r.Flavor == "fake", why);
    Check("没配置时返回 null 并说明", StorageAccess.Locate(null, out var why2) == null && why2.Contains("storage"), why2);
    Check("names", string.Join(",", StorageAccess.Names(r)) == "Inventory,Account");
    var v = StorageAccess.Get(r, "Inventory/coins", true, out var found);
    Check("get 路径取值", found && Convert.ToInt32(v) == 100, v);
    var dev = StorageAccess.Get(r, "Account/deviceId", true, out found);
    Check("redact 列出的存档打码", (string)dev == "***1234", dev);
    var pid = StorageAccess.Get(r, "account/playerId", true, out found);
    Check("玩家 id 不打码、存档名大小写不敏感", (string)pid == "p1", pid);
    var note = StorageAccess.Set(r, "Inventory/Coins", 250, true);
    var inv = (FakeSdk.Inventory)((System.Collections.IDictionary)typeof(FakeSdk.SaveManager).GetField("_saves", System.Reflection.BindingFlags.NonPublic|System.Reflection.BindingFlags.Instance).GetValue(FakeSdk.SaveManager.Instance))["Inventory"];
    Check("set 原地写入（字段名大小写按存档对齐）", inv.coins == 250, note);
    Check("按 save 表达式落盘", FakeSdk.SaveManager.Instance.dirty == 1 && FakeSdk.SaveManager.Instance.saved == 1 && note.Contains("测试提示"), note);
    var cfg2 = (Dictionary<string, object>)MiniJson.Parse(@"{""registries"":[{""flavor"":""m"",""map"":""FakeSdk.SaveManager.Instance._saves""}]}");
    var r2 = StorageAccess.Locate(cfg2, out var why3);
    Check("map 表达式直接给字典", r2 != null && r2.Map.Count == 2, why3);
    var note2 = StorageAccess.Set(r2, "Inventory/coins", 7, true);
    Check("没配 save 时只改内存并说明", inv.coins == 7 && note2.Contains("没有 save"), note2);
    var d2 = StorageAccess.Get(r2, "Account/deviceId", true, out found);
    Check("没配 redact 时不打码", (string)d2 == "ABCDEFGH1234", d2);
    var prof = new FakeCore.Prof(); FakeCore.SDK<FakeCore.IStore>.Instance = new FakeCore.Store(prof);
    var cfg3 = (Dictionary<string, object>)MiniJson.Parse(@"{""registries"":[{""flavor"":""g"",""owner"":""FakeCore.SDK<FakeCore.IStore>.Instance"",""base_type"":""StoreBase"",
       ""save"":[""$entry.Profile.Instance.UpdateLocalVersion()"",""$entry.Profile.Instance.ForceSaveToDisk()""]}]}");
    var r3 = StorageAccess.Locate(cfg3, out var why4);
    Check("泛型类型开头的 owner", r3 != null, why4);
    var n3 = StorageAccess.Set(r3, "Gold/n", 9, true);
    Check("$entry 落盘链", prof.v == 1 && prof.disk == 1, n3);
    Console.WriteLine(fails == 0 ? "全部通过" : ("失败 " + fails));
    Environment.Exit(fails);
  }
}
