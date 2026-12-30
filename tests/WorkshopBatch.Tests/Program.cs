// This file is subject to the terms and conditions defined
// in file 'LICENSE', which is part of this source code package.

// Modified by Workshop Batch Contributors on 2026-12-30 for isolated Workshop batch downloads.

using System.Text;
using System.Text.Json;
using DepotDownloader;
using SteamKit2;
using SteamKit2.Internal;
using Cli = DepotDownloader.Program;

namespace WorkshopBatchTests;

static class Tests
{
    static string work;
    static int passed;
    static void Check(bool ok, string why = "assertion") { if (!ok) throw new Exception(why); }
    static void Reject(Action action)
    {
        try { action(); } catch (Exception e) when (e is BatchError or InvalidDataException or ArgumentException or IOException) { return; }
        throw new Exception("accepted invalid input");
    }
    static async Task Case(string name, Func<Task> body)
    {
        await body();
        Console.WriteLine($"PASS {++passed}: {name}");
    }

    sealed class Fake : IWorkshopBatchSession
    {
        internal int Opens, Closes, Grants, Writes, Lookups;
        internal bool Login = true, Grant = true;
        internal Func<ulong[], List<PublishedFileDetails>> Reply = ids => ids.Reverse().Select(Item).ToList();
        internal Action<PublishedFileDetails, string, CancellationToken> Transfer = (f, stage, token) =>
            File.WriteAllText(Path.Combine(stage, "payload.txt"), f.publishedfileid.ToString());
        public bool Open(CancellationToken token) { Opens++; return Login; }
        public void Close() { Closes++; }
        public Task<bool> HasAppAccess(uint app, CancellationToken token) { Grants++; return Task.FromResult(Grant); }
        public Task<IReadOnlyList<PublishedFileDetails>> Resolve(uint app, ulong[] ids, CancellationToken token)
        {
            Lookups++; return Task.FromResult<IReadOnlyList<PublishedFileDetails>>(Reply(ids));
        }
        public Task Download(uint app, PublishedFileDetails item, string stage, CancellationToken token)
        {
            Writes++; Transfer(item, stage, token); return Task.CompletedTask;
        }
    }

    sealed class ReplyHandler(System.Net.HttpStatusCode status, byte[] data) : HttpMessageHandler
    {
        internal int Calls;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            Calls++;
            return Task.FromResult(new HttpResponseMessage(status) { Content = new ByteArrayContent(data) });
        }
    }

    static PublishedFileDetails Item(ulong id) => new()
    {
        publishedfileid = id, result = (uint)EResult.OK, consumer_appid = 42, creator_appid = 777,
        hcontent_file = 201, file_type = (uint)EWorkshopFileType.Community
    };

    static string[] Args(string content, string root = null)
    {
        var list = Path.Combine(work, Guid.NewGuid().ToString("N") + ".txt");
        File.WriteAllText(list, content, new UTF8Encoding(true));
        return ["-app", "42", "-pubfile-list", list, "-dir", root ?? Path.Combine(work, Guid.NewGuid().ToString("N")), "-username", "fixture"];
    }

    static async Task<(int Exit, (string Id, string Status, string Why)[] Rows)> Run(WorkshopBatch p, Fake f, CancellationToken token = default, TimeSpan? timeout = null)
    {
        using var w = new StringWriter();
        var code = await p.Run(f, w, token, timeout);
        var rows = w.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries).Select(line =>
        {
            using var j = JsonDocument.Parse(line);
            var o = j.RootElement;
            return (o.GetProperty("publishedFileId").GetString(), o.GetProperty("status").GetString(), o.GetProperty("reason").GetString());
        }).ToArray();
        Check(rows.Length == p.Ids.Count);
        Check(rows.Select(x => x.Item1).SequenceEqual(p.Ids.Select(x => x.ToString())));
        return (code, rows);
    }

    static DepotManifest Manifest(params (string Path, EDepotFileFlag Flag)[] files) => new()
    {
        DepotID = 7, ManifestGID = 9, FilenamesEncrypted = false,
        Files = files.Select(f => new DepotManifest.FileData(f.Path, [], f.Flag, 0, System.Security.Cryptography.SHA1.HashData([]), null, false, 0)).ToList()
    };

    static async Task Main()
    {
        work = Directory.CreateTempSubdirectory("workshop-batch-tests-").FullName;
        try
        {
            await Case("validated list, BOM, LF/CRLF and exact 64-bit IDs", () =>
            {
                var p = WorkshopBatch.Read(Args("\n1\r\n 9007199254740993 \n"));
                Check(p.AppId == 42 && p.Ids.SequenceEqual(new ulong[] { 1, 9007199254740993 })); return Task.CompletedTask;
            });
            await Case("invalid, duplicate, signed, sentinel, over-limit and malformed UTF-8 lists", () =>
            {
                foreach (var bad in new[] { "", "\n", "0", "-1", "+1", "1 2", "1\n01", "1.0", "18446744073709551615", "18446744073709551616", "https://example.invalid/", "١", new string('9', 262145), string.Join('\n', Enumerable.Range(1, 10001)) })
                    Reject(() => WorkshopBatch.Read(Args(bad)));
                var a = Args("1"); File.WriteAllBytes(a[3], [255]); Reject(() => WorkshopBatch.Read(a)); return Task.CompletedTask;
            });
            await Case("rejects unknown/duplicate/conflicting options and unsupported auth combinations", () =>
            {
                var a = Args("1");
                foreach (string[] tail in new string[][] { ["-pubfile", "2"], ["-ugc", "2"], ["-manifest-only"], ["-depot", "7"], ["-app", "1"], ["-QR"], ["-extra"], ["-max-downloads", "0"], ["-max-downloads", "33"], ["-loginid", "x"] })
                    Reject(() => WorkshopBatch.Read([.. a, .. tail]));
                Reject(() => WorkshopBatch.Read(a[..^2]));
                Reject(() => WorkshopBatch.Read([.. a[..^2], "-qr", "-password", "private"]));
                Check(WorkshopBatch.Read([.. a[..^2], "-qr", "-loginid", "8"]).LoginId == 8);
                return Task.CompletedTask;
            });
            await Case("bulk lookup out of order; two pages, one login, one close, isolated same-name files", async () =>
            {
                var p = WorkshopBatch.Read(Args(string.Join('\n', Enumerable.Range(1, WorkshopBatch.LookupSize + 1))));
                var f = new Fake(); var (code, rows) = await Run(p, f);
                Check(code == 0 && rows.All(x => x.Status == "downloaded") && f.Opens == 1 && f.Grants == 1 && f.Lookups == 2 && f.Closes == 1);
                foreach (var id in p.Ids) Check(File.ReadAllText(Path.Combine(p.Root, id.ToString(), "payload.txt")) == id.ToString());
                Check(!Directory.EnumerateDirectories(p.Root, "*.partial").Any());
            });
            await Case("real batch CLI dispatch, clean NDJSON stdout, no passwords in results", async () =>
            {
                var a = Args("91\n92"); var f = new Fake();
                f.Transfer = (row, stage, token) => { Console.WriteLine("human progress"); File.WriteAllText(Path.Combine(stage, "x"), "x"); };
                var savedOut = Console.Out; var savedError = Console.Error;
                using var stdout = new StringWriter(); using var stderr = new StringWriter();
                int code;
                Console.SetOut(stdout); Console.SetError(stderr);
                try { code = await Cli.RunWorkshopBatch([.. a, "-password", "test-only-value"], _ => f); }
                finally { Console.SetOut(savedOut); Console.SetError(savedError); }
                var lines = stdout.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries);
                Check(code == 0 && lines.Length == 2 && f.Opens == 1 && f.Closes == 1);
                Check(lines.All(l => JsonDocument.Parse(l).RootElement.GetProperty("status").GetString() == "downloaded"));
                Check(stderr.ToString().Contains("human progress") && !stdout.ToString().Contains("test-only-value"));
            });
            await Case("authentication or app denial performs no lookups or transfers", async () =>
            {
                foreach (var login in new[] { false, true })
                {
                    var f = new Fake { Login = login, Grant = false };
                    var (code, r) = await Run(WorkshopBatch.Read(Args("1\n2")), f);
                    Check(code == 1 && f.Lookups == 0 && f.Writes == 0 && f.Closes == 1 && r.All(x => x.Status == "not_started"));
                    Check(r.All(x => x.Why == (login ? "app_access_denied" : "authentication_failed")));
                }
            });
            await Case("missing, wrong consumer, denied, unavailable, collection and unsupported item fail independently", async () =>
            {
                var f = new Fake { Reply = ids =>
                {
                    var l = ids.Select(Item).ToList(); l.RemoveAt(0); l[0].consumer_appid = 777;
                    l[1].result = (uint)EResult.AccessDenied; l[2].hcontent_file = 0;
                    l[3].file_type = (uint)EWorkshopFileType.Collection; l[4].file_type = uint.MaxValue; return l;
                }};
                var (code, rows) = await Run(WorkshopBatch.Read(Args("1\n2\n3\n4\n5\n6\n7")), f);
                Check(code == 1 && f.Writes == 1 && rows.Select(x => x.Why).SequenceEqual(new[] { "missing_item", "wrong_app", "item_unavailable", "missing_content", "collection_not_expanded", "unsupported_type", "ok" }));
            });
            await Case("unexpected or duplicate lookup records fail the group closed", async () =>
            {
                foreach (var id in new ulong[] { 1, 555 })
                {
                    var f = new Fake { Reply = _ => [Item(1), Item(id)] }; var (code, r) = await Run(WorkshopBatch.Read(Args("1\n2")), f);
                    Check(code == 1 && f.Writes == 0 && r.All(x => x.Why == "ambiguous_lookup"));
                }
            });
            await Case("Steam limit stops the queue; no alternate accounts, endpoints or retries", async () =>
            {
                var f = new Fake { Reply = ids => { var l = ids.Select(Item).ToList(); l[1].result = (uint)EResult.RateLimitExceeded; return l; }};
                var (code, r) = await Run(WorkshopBatch.Read(Args("1\n2\n3")), f);
                Check(code == 1 && f.Opens == 1 && f.Lookups == 1 && f.Writes == 1 && r[1].Why == "rate_limited" && r[2].Status == "not_started");
            });
            await Case("existing target unchanged; partial failure cleaned and following item still completes", async () =>
            {
                var p = WorkshopBatch.Read(Args("1\n2\n3")); Directory.CreateDirectory(Path.Combine(p.Root, "1"));
                var sentinel = Path.Combine(p.Root, "1", "payload.txt"); File.WriteAllText(sentinel, "original");
                var f = new Fake { Transfer = (row, stage, token) =>
                {
                    File.WriteAllText(Path.Combine(stage, "payload.txt"), "new"); if (row.publishedfileid == 2) throw new IOException();
                }};
                var (code, rows) = await Run(p, f);
                Check(code == 1 && rows.Select(x => x.Why).SequenceEqual(new[] { "target_exists", "download_failed", "ok" }));
                Check(File.ReadAllText(sentinel) == "original" && !Directory.Exists(Path.Combine(p.Root, "2")) && !Directory.EnumerateDirectories(p.Root, "*.partial").Any());
            });
            await Case("target appearing during download is never replaced", async () =>
            {
                var p = WorkshopBatch.Read(Args("1")); var f = new Fake { Transfer = (row, stage, token) =>
                {
                    File.WriteAllText(Path.Combine(stage, "x"), "x"); Directory.CreateDirectory(Path.Combine(p.Root, "1"));
                    File.WriteAllText(Path.Combine(p.Root, "1", "marker"), "owner");
                }};
                var (code, rows) = await Run(p, f);
                Check(code == 1 && rows[0].Why == "target_exists" && !File.Exists(Path.Combine(p.Root, "1", "x")) && File.Exists(Path.Combine(p.Root, "1", "marker")));
            });
            await Case("cancellation before login or during transfer leaves only completed targets", async () =>
            {
                using var stop = new CancellationTokenSource(); var p = WorkshopBatch.Read(Args("1\n2\n3"));
                var f = new Fake { Transfer = (row, stage, token) => { File.WriteAllText(Path.Combine(stage, "x"), "x"); if (row.publishedfileid == 2) stop.Cancel(); }};
                var (code, rows) = await Run(p, f, stop.Token);
                Check(code == 130 && rows.Select(x => x.Status).SequenceEqual(new[] {"downloaded", "cancelled", "cancelled"}) && f.Writes == 2 && f.Closes == 1);
                Check(Directory.GetDirectories(p.Root).Length == 1 && Directory.Exists(Path.Combine(p.Root, "1")));
                var unopened = new Fake(); var again = await Run(WorkshopBatch.Read(Args("1\n2")), unopened, stop.Token);
                Check(again.Exit == 130 && unopened.Opens == 0 && unopened.Closes == 0);
            });
            await Case("a timed-out item unwinds before another item can use the session", async () =>
            {
                var p = WorkshopBatch.Read(Args("1\n2"));
                var f = new Fake { Transfer = (row, stage, token) =>
                {
                    File.WriteAllText(Path.Combine(stage, "partial"), "x");
                    Check(token.WaitHandle.WaitOne(TimeSpan.FromSeconds(1)));
                    token.ThrowIfCancellationRequested();
                }};
                var (code, rows) = await Run(p, f, timeout: TimeSpan.FromMilliseconds(20));
                Check(code == 1 && f.Writes == 1 && f.Closes == 1 && !Directory.EnumerateFileSystemEntries(p.Root).Any());
                Check(rows[0].Status == "failed" && rows[0].Why == "item_timeout" && rows[1].Status == "not_started");
            });
            await Case("symlink root never receives writes; existing or dangling child link is not followed", async () =>
            {
                if (OperatingSystem.IsWindows()) return; // Windows symlink creation may require privileges.
                var real = Directory.CreateDirectory(Path.Combine(work, "real")).FullName; var link = Path.Combine(work, "link");
                Directory.CreateSymbolicLink(link, real);
                var f = new Fake(); var res = await Run(WorkshopBatch.Read(Args("1", link)), f);
                Check(res.Exit == 1 && res.Rows[0].Why == "invalid_output_root" && f.Opens == 0 && !Directory.EnumerateFileSystemEntries(real).Any());
                var p = WorkshopBatch.Read(Args("99")); Directory.CreateDirectory(p.Root);
                File.CreateSymbolicLink(Path.Combine(p.Root, "99"), Path.Combine(real, "absent"));
                res = await Run(p, new Fake()); Check(res.Rows[0].Why == "target_exists");
            });
            await Case("directory, identity, reserved names, collisions and link manifest policy", () =>
            {
                var dir = EDepotFileFlag.Directory; var file = (EDepotFileFlag)0;
                WorkshopPaths.CheckManifest(Manifest(("content/x", file), ("content", dir), ("content/y", file)), 7, 9);
                Reject(() => WorkshopPaths.CheckManifest(Manifest(("file", file)), 7, 10));
                foreach (var n in new[] { "../name", "/name", "aux.txt", "dir/COM1.bin", "name:stream", ".DepotDownloader/x", "DIR~1/file", "name.", "a//b" })
                    Reject(() => WorkshopPaths.CheckRelativeFile(n));
                Reject(() => WorkshopPaths.CheckManifest(Manifest(("File", file), ("file", file)), 7, 9));
                Reject(() => WorkshopPaths.CheckManifest(Manifest(("dir", file), ("dir/file", file)), 7, 9));
                Reject(() => WorkshopPaths.CheckManifest(Manifest(("link", EDepotFileFlag.Symlink)), 7, 9));
                Reject(() => WorkshopPaths.CheckManifest(Manifest(("dir", dir)), 7, 9)); return Task.CompletedTask;
            });
            await Case("manifest layout, size and actual file hash must match before publication", async () =>
            {
                var stage = Directory.CreateDirectory(Path.Combine(work, "verify")).FullName;
                byte[] good = [12, 34, 56];
                var file = new DepotManifest.FileData("content.bin", [], 0, 3, System.Security.Cryptography.SHA1.HashData(good), null, false, 1);
                var m = new DepotManifest { DepotID = 7, ManifestGID = 9, Files = [file] };
                Reject(() => WorkshopPaths.CheckManifest(m, 7, 9));
                file.Chunks.Add(new DepotManifest.ChunkData(new byte[20], 0, 0, 3, 3));
                WorkshopPaths.CheckManifest(m, 7, 9);
                var path = Path.Combine(stage, "content.bin");
                foreach (byte[] wrong in new byte[][] { [0, 0], [0, 0, 0] })
                {
                    File.WriteAllBytes(path, wrong);
                    var rejected = false;
                    try { await WorkshopPaths.VerifyPayload(m, stage, default); } catch (BatchError ex) { rejected = ex.Message == "content_integrity_failed"; }
                    Check(rejected);
                }
                File.WriteAllBytes(path, good);
                await WorkshopPaths.VerifyPayload(m, stage, default);
                file.Chunks.Add(new DepotManifest.ChunkData(new byte[20], 0, 1, 1, 1));
                Reject(() => WorkshopPaths.CheckManifest(m, 7, 9));
            });
            await Case("source host, HTTPS, port and metadata size checks", async () =>
            {
                foreach (var url in new[] { "http://cdn.steamusercontent.com/ugc/1", "https://cdn.steamusercontent.com.example.invalid/ugc/1", "https://user@steamusercontent.com/ugc/1", "https://steamusercontent.com:1234/ugc/1", "https://steamusercontent.com/not-ugc/" }) Reject(() => WorkshopPaths.CheckWebUri(url));
                WorkshopPaths.CheckWebUri("https://cdn.steamusercontent.com/ugc/1/2/");
                using var writable = new MemoryStream();
                await SteamWorkshopBatchSession.CopyExact(new MemoryStream([1,2,3]), writable, 3, default);
                Check(writable.Length == 3);
                foreach (var n in new ulong[] { 2, 4 })
                {
                    var rejected = false;
                    try { await SteamWorkshopBatchSession.CopyExact(new MemoryStream([1,2,3]), Stream.Null, n, default); }
                    catch (BatchError e) { rejected = e.Message == "web_size_mismatch"; }
                    Check(rejected);
                }
            });
            await Case("direct transfer only accepts exact complete bytes from a Steam-provided source; redirects and errors never publish", async () =>
            {
                var row = Item(1); row.file_url = "https://cdn.steamusercontent.com/ugc/1/2/"; row.filename = "data/content.bin"; row.file_size = 3;
                foreach (var status in new[] { System.Net.HttpStatusCode.OK, System.Net.HttpStatusCode.Redirect, System.Net.HttpStatusCode.PartialContent, System.Net.HttpStatusCode.Forbidden, System.Net.HttpStatusCode.TooManyRequests })
                {
                    var dir = Directory.CreateDirectory(Path.Combine(work, Guid.NewGuid().ToString("N"))).FullName;
                    var handler = new ReplyHandler(status, [4, 5, 6]); using var http = new HttpClient(handler);
                    var accepted = true;
                    try { await SteamWorkshopBatchSession.DownloadWebFile(row, dir, http, default); }
                    catch (BatchError ex) { accepted = false; Check(ex.Stop == (status == System.Net.HttpStatusCode.TooManyRequests)); }
                    var output = Path.Combine(dir, "data", "content.bin");
                    Check(accepted == (status == System.Net.HttpStatusCode.OK) && handler.Calls == 1 && File.Exists(output) == accepted);
                    if (accepted) Check(File.ReadAllBytes(output).SequenceEqual(new byte[] { 4,5,6 }));
                }
            });
            await Case("per-target depot stores cannot overwrite another manifest for the same depot", () =>
            {
                var a = Path.Combine(work, "one.config"); var b = Path.Combine(work,"two.config");
                var first = DepotConfigStore.LoadFromFile(a); var second = DepotConfigStore.LoadFromFile(b);
                first.InstalledManifestIDs[7] = 10; second.InstalledManifestIDs[7] = 20; second.Save(); first.Save();
                Check(DepotConfigStore.LoadFromFile(a).InstalledManifestIDs[7] == 10 && DepotConfigStore.LoadFromFile(b).InstalledManifestIDs[7] == 20); return Task.CompletedTask;
            });
            Console.WriteLine($"{passed} offline test groups passed.");
        }
        finally { Directory.Delete(work, recursive: true); }
    }
}
