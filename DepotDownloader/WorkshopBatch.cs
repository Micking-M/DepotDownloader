// This file is subject to the terms and conditions defined
// in file 'LICENSE', which is part of this source code package.

// Modified by Workshop Batch Contributors on 2026-12-30 for isolated Workshop batch downloads.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using SteamKit2;
using SteamKit2.Internal;

namespace DepotDownloader;

internal interface IWorkshopBatchSession
{
    bool Open(CancellationToken token);
    Task<bool> HasAppAccess(uint appId, CancellationToken token);
    Task<IReadOnlyList<PublishedFileDetails>> Resolve(uint appId, ulong[] ids, CancellationToken token);
    Task Download(uint appId, PublishedFileDetails item, string stage, CancellationToken token);
    void Close();
}

internal sealed class BatchError(string code, bool stop = false) : Exception(code)
{
    internal bool Stop { get; } = stop;
}

internal sealed class WorkshopBatch
{
    internal const int LookupSize = 50;
    internal const int MaxItems = 10000;
    internal uint AppId { get; private set; }
    internal string Root { get; private set; }
    internal string Username { get; private set; }
    internal string Password { get; private set; }
    internal bool Qr { get; private set; }
    internal bool Remember { get; private set; }
    internal bool NoMobile { get; private set; }
    internal uint? LoginId { get; private set; }
    internal int MaxDownloads { get; private set; } = 8;
    internal List<ulong> Ids { get; } = [];

    internal static WorkshopBatch Read(string[] args)
    {
        var plan = new WorkshopBatch();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string listFile = null;
        for (var i = 0; i < args.Length; i++)
        {
            var key = args[i].ToLowerInvariant();
            if (!seen.Add(key))
                throw new InvalidDataException("Duplicate batch option.");
            string Value()
            {
                if (++i >= args.Length || string.IsNullOrWhiteSpace(args[i]) || args[i].StartsWith('-'))
                    throw new InvalidDataException("Missing option value.");
                return args[i];
            }

            switch (key)
            {
                case "-app":
                    if (!uint.TryParse(Value(), NumberStyles.None, CultureInfo.InvariantCulture, out var app) || app is 0 or uint.MaxValue)
                        throw new InvalidDataException("Invalid app ID.");
                    plan.AppId = app;
                    break;
                case "-pubfile-list": listFile = Value(); break;
                case "-dir": plan.Root = Path.GetFullPath(Value()); break;
                case "-username": plan.Username = Value(); break;
                case "-password": plan.Password = Value(); break;
                case "-qr": plan.Qr = true; break;
                case "-remember-password": plan.Remember = true; break;
                case "-no-mobile": plan.NoMobile = true; break;
                case "-loginid":
                    if (!uint.TryParse(Value(), NumberStyles.None, CultureInfo.InvariantCulture, out var loginId))
                        throw new InvalidDataException("Invalid login ID.");
                    plan.LoginId = loginId;
                    break;
                case "-max-downloads":
                    if (!int.TryParse(Value(), NumberStyles.None, CultureInfo.InvariantCulture, out var max) || max is < 1 or > 32)
                        throw new InvalidDataException("Expected 1 to 32 chunk workers.");
                    plan.MaxDownloads = max;
                    break;
                default: throw new InvalidDataException("Unsupported option in Workshop batch mode.");
            }
        }

        if (plan.AppId == 0 || listFile == null || plan.Root == null || plan.Qr == (plan.Username != null) ||
            (plan.Password != null && plan.Username == null) || (plan.Qr && plan.NoMobile))
            throw new InvalidDataException("Use -app, -pubfile-list, -dir and exactly one of -username or -qr.");

        // Read from the opened handle with a hard cap, not a raceable FileInfo length.
        const int maxBytes = 256 * 1024;
        var sourcePath = Path.GetFullPath(listFile);
        if (OperatingSystem.IsWindows() && sourcePath.StartsWith(@"\\"))
            throw new InvalidDataException("The Workshop list must be on a local path.");
        var source = new FileInfo(sourcePath);
        if (!source.Exists || (source.Attributes & (FileAttributes.ReparsePoint | FileAttributes.Directory | FileAttributes.Device)) != 0 ||
            source.Length is 0 or > maxBytes)
            throw new InvalidDataException("Expected a nonempty regular Workshop list of at most 256 KiB.");
        using var stream = File.OpenRead(sourcePath);
        var bytes = new byte[maxBytes + 1];
        var count = stream.ReadAtLeast(bytes, bytes.Length, throwOnEndOfStream: false);
        if (count > maxBytes)
            throw new InvalidDataException("Workshop list exceeds 256 KiB.");
        var input = new UTF8Encoding(false, true).GetString(bytes, 0, count);
        using var reader = new StringReader(input.TrimStart('\uFEFF'));
        var ids = new HashSet<ulong>();
        while (reader.ReadLine() is { } line)
        {
            var value = line.Trim();
            if (value.Length == 0) continue;
            if (!ulong.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out var id) ||
                id is 0 or ulong.MaxValue || !ids.Add(id) || ids.Count > MaxItems)
                throw new InvalidDataException("Expected up to 10000 distinct positive PublishedFileIds, one per line.");
            plan.Ids.Add(id);
        }
        if (plan.Ids.Count == 0)
            throw new InvalidDataException("Empty Workshop list.");
        return plan;
    }

    // JSON values below are closed status codes and numbers, never remote text, paths or credentials.
    internal async Task<int> Run(IWorkshopBatchSession session, TextWriter results, CancellationToken token, TimeSpan? itemTimeout = null)
    {
        var next = 0;
        var errors = false;
        var openAttempted = false;
        var finish = "session_failed";
        void Emit(string status, string reason)
        {
            results.WriteLine($"{{\"publishedFileId\":\"{Ids[next].ToString(CultureInfo.InvariantCulture)}\",\"status\":\"{status}\",\"reason\":\"{reason}\"}}");
            results.Flush();
            next++;
            errors |= status != "downloaded";
        }
        try
        {
            token.ThrowIfCancellationRequested();
            finish = "invalid_output_root";
            WorkshopPaths.CheckRoot(Root, create: true);
            finish = "authentication_failed";
            openAttempted = true;
            if (!session.Open(token)) throw new BatchError(finish, true);
            finish = "app_access_unavailable";
            if (!await session.HasAppAccess(AppId, token)) throw new BatchError("app_access_denied", true);
            foreach (var group in Ids.Chunk(LookupSize))
            {
                token.ThrowIfCancellationRequested();
                finish = "lookup_failed";
                var reply = await session.Resolve(AppId, group, token);
                var wanted = group.ToHashSet();
                var byId = new Dictionary<ulong, PublishedFileDetails>();
                foreach (var row in reply)
                {
                    if (row == null || !wanted.Contains(row.publishedfileid) || !byId.TryAdd(row.publishedfileid, row))
                        throw new BatchError("ambiguous_lookup", true);
                }
                foreach (var id in group)
                {
                    token.ThrowIfCancellationRequested();
                    try
                    {
                        if (!byId.TryGetValue(id, out var item)) throw new BatchError("missing_item");
                        ValidateItem(AppId, item);
                        await StageAndPublish(id, item, session, token, itemTimeout ?? TimeSpan.FromHours(2));
                    }
                    catch (Exception) when (token.IsCancellationRequested) { throw new OperationCanceledException(token); }
                    catch (BatchError ex) when (ex.Stop)
                    {
                        Emit("failed", ex.Message);
                        throw;
                    }
                    catch (Exception ex)
                    {
                        Emit("failed", ex is BatchError b ? b.Message : "download_failed");
                        continue;
                    }
                    Emit("downloaded", "ok");
                }
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { finish = "cancelled"; }
        catch (BatchError ex) { finish = ex.Message; }
        catch (Exception) { /* Keep the stage-specific code, never a sensitive HTTP or login diagnostic. */ }
        finally
        {
            if (openAttempted)
            {
                try { session.Close(); }
                catch (Exception) { errors = true; Console.Error.WriteLine("Workshop session cleanup failed."); }
            }
        }
        var cancelled = token.IsCancellationRequested;
        while (next < Ids.Count) Emit(cancelled ? "cancelled" : "not_started", cancelled ? "cancelled" : finish);
        return cancelled ? 130 : errors ? 1 : 0;
    }

    internal static void ValidateItem(uint appId, PublishedFileDetails item)
    {
        var result = (EResult)item.result;
        if (result == EResult.RateLimitExceeded) throw new BatchError("rate_limited", true);
        if (result != EResult.OK) throw new BatchError("item_unavailable");
        if (item.consumer_appid != appId) throw new BatchError("wrong_app");
        if ((EWorkshopFileType)item.file_type == EWorkshopFileType.Collection) throw new BatchError("collection_not_expanded");
        if (!ContentDownloader.IsSupportedWorkshopFile((EWorkshopFileType)item.file_type))
            throw new BatchError("unsupported_type");
        if (!string.IsNullOrEmpty(item.file_url))
        {
            WorkshopPaths.CheckWebUri(item.file_url);
            WorkshopPaths.CheckRelativeFile(item.filename);
        }
        else if (item.hcontent_file is 0 or ulong.MaxValue) throw new BatchError("missing_content");
    }

    private async Task StageAndPublish(ulong id, PublishedFileDetails item, IWorkshopBatchSession session, CancellationToken token, TimeSpan timeout)
    {
        WorkshopPaths.CheckRoot(Root);
        var target = Path.Combine(Root, id.ToString(CultureInfo.InvariantCulture));
        if (WorkshopPaths.Attributes(target) != null) throw new BatchError("target_exists");
        var stage = Path.Combine(Root, $".workshop-{Guid.NewGuid():N}.partial");
        if (WorkshopPaths.Attributes(stage) != null) throw new BatchError("staging_unavailable");
        Directory.CreateDirectory(stage);
        var published = false;
        try
        {
            using var itemStop = CancellationTokenSource.CreateLinkedTokenSource(token);
            itemStop.CancelAfter(timeout);
            try
            {
                await session.Download(AppId, item, stage, itemStop.Token);
                itemStop.Token.ThrowIfCancellationRequested();
            }
            catch (Exception) when (itemStop.IsCancellationRequested && !token.IsCancellationRequested)
            {
                // No later item may inherit an uncertain session after a transport timeout.
                throw new BatchError("item_timeout", true);
            }
            token.ThrowIfCancellationRequested();
            if (!Directory.EnumerateFileSystemEntries(stage).Any()) throw new BatchError("empty_payload");
            WorkshopPaths.CheckRoot(stage);
            if (WorkshopPaths.Attributes(target) != null) throw new BatchError("target_exists");
            token.ThrowIfCancellationRequested();
            Directory.Move(stage, target); // Same parent, no replacement; publish only a completed item.
            published = true;
        }
        finally
        {
            if (!published)
            {
                try { Directory.Delete(stage, recursive: true); }
                catch (Exception) { Console.Error.WriteLine($"Could not remove staging directory {Path.GetFileName(stage)}."); }
            }
        }
    }
}
